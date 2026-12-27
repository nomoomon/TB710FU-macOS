#!/bin/bash
# Manual T28 test on macOS. The default pass only inspects the registered app.
# As in OPPO's app_launch_matrix, observe process and window separately.
set -eu
set -o pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin

[[ $# == 1 || ( $# == 2 && $2 == --launch ) ]] && [[ $1 =~ ^[A-Za-z0-9.-]+$ ]] ||
    { echo "Usage: bash $0 <bundle-id> [--launch]" >&2; exit 2; }
bid=$1
[[ "$(stat -f %u /dev/console)" == "$(id -u)" ]] || exit 2
outer=$(osascript -l JavaScript - "$bid" <<'JXA'
ObjC.import('AppKit')
function run(argv) {
    const url = $.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier(argv[0])
    if (!url || url.isNil()) return ''
    return String(ObjC.unwrap(url.path)).replace(/^\/System\/Volumes\/Data\//, '/').replace(/\/$/, '')
}
JXA
)
# Only the registered outer bundle is a valid launch target. Verify the real
# WrappedBundle object independently of the localized name shown in Apps.
if [[ "$outer" != /Applications/*.app || "${outer%/*}" != /Applications ||
      -L "$outer" || ! -L "$outer/WrappedBundle" || -L "$outer/Wrapper" ]]; then
    echo registered_outer=0
    exit 1
fi
inner=$(cd -P "$outer/WrappedBundle" && pwd -P)
[[ "$inner" == *.app && "${inner%/*}" -ef "$outer/Wrapper" ]] || exit 1
field() { plutil -extract "$1" raw "$inner/Info.plist" 2>/dev/null; }
[[ "$(field CFBundleIdentifier)" == "$bid" && "$(field DTPlatformName)" == iphoneos &&
   "$(field CFBundlePackageType)" == APPL ]] || exit 1
echo registered_outer=1
exe=$(field CFBundleExecutable)
[[ -n "$exe" && "$exe" != */* && -f "$inner/$exe" && -x "$inner/$exe" ]] || exit 1
echo executable_present=1
mdfind -0 "kMDItemCFBundleIdentifier == \"$bid\"" | (
    top=0 nested=0 other=0
    while IFS= read -r -d '' hit; do
        if [[ "$hit" -ef "$outer" ]]; then top=1
        elif [[ "$hit" -ef "$inner" ]]; then nested=1
        else other=$((other + 1))
        fi
    done
    printf 'index_outer=%d\nindex_inner=%d\nindex_other=%d\n' "$top" "$nested" "$other"
)

observe() {
    osascript -l JavaScript - "$bid" "$1" "$outer" "$inner" <<'JXA'
ObjC.import('AppKit')
ObjC.import('CoreFoundation')
ObjC.import('CoreGraphics')
function run(argv) {
    const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(argv[0])
    const n = Number(apps.count), app = n === 1 ? apps.firstObject : null
    let target = false, active = false, shown = 0
    if (app) {
        const url = app.bundleURL.URLByResolvingSymlinksInPath
        const path = String(ObjC.unwrap(url.path)).replace(/^\/System\/Volumes\/Data\//, '/').replace(/\/$/, '')
        const normalized = p => p.replace(/^\/System\/Volumes\/Data\//, '/')
        target = path === normalized(argv[2]) || path === normalized(argv[3])
        active = Boolean(app.active)
        const pid = Number(app.processIdentifier)
        const windows = $.CGWindowListCopyWindowInfo(17, 0)
        for (let i = 0; i < Number($.CFArrayGetCount(windows)); ++i) {
            const w = ObjC.castRefToObject($.CFArrayGetValueAtIndex(windows, i))
            const numeric = k => Number(ObjC.unwrap(w.objectForKey($(k))))
            if (numeric('kCGWindowOwnerPID') !== pid || numeric('kCGWindowLayer') !== 0 ||
                numeric('kCGWindowAlpha') <= 0) continue
            const bounds = ObjC.deepUnwrap(w.objectForKey($('kCGWindowBounds')))
            if (bounds.Width > 1 && bounds.Height > 1) ++shown
        }
    }
    return ['running=' + n, 'matching_app=' + Number(target), 'active=' + Number(active),
            'visible_windows=' + shown].map(s => argv[1] + '_' + s).join('\n')
}
JXA
}
before=$(observe before)
printf '%s\n' "$before"
[[ $# == 2 ]] || exit 0
grep -qx 'before_running=0' <<< "$before" || { echo launch_attempts=0; exit 2; }
echo launch_attempts=1
rc=0
result=$(open "$outer" 2>&1) || rc=$?
printf 'launch_exit=%d\n' "$rc"
case "$result" in *NSPOSIXErrorDomain*153*) echo posix_153=1;; *) echo posix_153=0;; esac
case "$result" in *RBSRequestErrorDomain*5*) echo rbs_5=1;; *) echo rbs_5=0;; esac
unset result
sleep 3
observe after3
[[ "$rc" == 0 ]] || exit 1
sleep 7
last=$(observe after10)
printf '%s\n' "$last"
# A resident process or a successful open command alone is insufficient.
# A visible window still needs the user's visual check for usable content.
grep -qx 'after10_matching_app=1' <<< "$last" && grep -Eq '^after10_visible_windows=[1-9][0-9]*$' <<< "$last"
