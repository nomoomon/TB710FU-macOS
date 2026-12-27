"""Apply the TB710FU app compatibility patches to the pinned Darwin sources."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "patches/xnu/platform"
PIPE = PLATFORM / "0048-tb710fu-pipe2-retval.patch"
MIRROR = PLATFORM / "0049-tb710fu-bindfs-app-cache.patch"
VOLFS = PLATFORM / "0050-tb710fu-volfs-union-lookup.patch"
CACHE = ROOT / ".work/dev-sync-1538fecc/check-xnu"
LOCK = json.loads((ROOT / "upstream.lock.json").read_bytes())


def archived(archive, prefix, name, expected):
    with tarfile.open(CACHE / archive) as src:
        data = src.extractfile(f"{prefix}/{name}").read()
    if sha256(data).hexdigest() != expected:
        raise AssertionError(name)
    return data


def apply(tmp, target, patch):
    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--whitespace=nowarn",
                    "--include=" + target, "-"], input=patch, cwd=tmp, check=True,
                   env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(tmp.parent)))


def run_c(tmp, code):
    source = tmp / "check.c"
    source.write_text(code)
    binary = tmp / "check.exe"
    subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=c11",
                    "-Wall", "-Wextra", "-Werror", str(source), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


PIPE_TEST = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
#ifndef __unused
#define __unused __attribute__((unused))
#endif
enum { O_NONBLOCK=4, O_CLOEXEC=0x01000000, O_CLOFORK=0x08000000 };
typedef int proc_t, kauth_cred_t;
struct pipe2_args { int32_t *fildes; int flags; };
static unsigned allocated, copied, closed;
static int result, flags_seen;
static int pipe_common(proc_t p, int flags, int32_t *fd) {
    assert(p==1); flags_seen=flags; ++allocated;
    if (result) return result;
    fd[0]=9; fd[1]=12; return 0;
}
static int copyout(const void *from, int32_t *to, size_t size) {
    assert(size==2*sizeof(*to)); ++copied;
    if (!to) return EFAULT;
    memcpy(to,from,size); return 0;
}
static int current_cached_proc_cred(proc_t p) { assert(p==1); return 2; }
static void close_nocancel(proc_t p, int cred, int fd) {
    assert(p==1 && cred==2 && fd==(closed==0?9:12)); ++closed;
}
@BEFORE@
@AFTER@
int main(void) {
    int32_t pair[2]={-1,-1}, regs[2]={0,0};
    struct pipe2_args req={pair,0};
    assert(before(1,&req,regs)==0 && pair[0]==9 && pair[1]==12);
    memcpy(pair,regs,sizeof(pair)); /* Darwin 26 arm64 libsystem return */
    assert(pair[0]==0 && pair[1]==0);
    allocated=copied=0;
    const int flags[]={0,O_NONBLOCK,O_CLOEXEC,O_CLOFORK,O_NONBLOCK|O_CLOEXEC|O_CLOFORK};
    for (unsigned i=0; i<sizeof(flags)/sizeof(flags[0]); ++i) {
        req.flags=flags[i]; pair[0]=pair[1]=regs[0]=regs[1]=-1;
        assert(after(1,&req,regs)==0 && flags_seen==flags[i]);
        assert(pair[0]==9 && pair[1]==12);
        memcpy(pair,regs,sizeof(pair));
        assert(pair[0]==9 && pair[1]==12 && !closed);
    }
    regs[0]=regs[1]=-1; req.flags=1;
    assert(after(1,&req,regs)==EINVAL && allocated==5 && copied==5);
    result=EMFILE; req.flags=0;
    assert(after(1,&req,regs)==EMFILE && allocated==6 && copied==5 && !closed);
    result=0; req.fildes=NULL;
    assert(after(1,&req,regs)==EFAULT && copied==6 && closed==2);
    assert(regs[0]==-1 && regs[1]==-1);
}
"""

MIRROR_TEST = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#define uuid_t test_uuid
#define fsid_t test_fsid
typedef uint8_t uuid_t[16];
typedef struct { int32_t val[2]; } fsid_t;
struct vfsstatfs { char f_mntonname[128]; fsid_t f_fsid; };
struct mount { struct vfsstatfs stats; };
struct bind_mount { unsigned bindm_flags; };
typedef struct { unsigned commonattr,volattr,dirattr,fileattr,forkattr; } attrset;
typedef struct { attrset validattr,nativeattr; } vol_attributes_attr_t;
struct vfs_attr { unsigned active,supported; vol_attributes_attr_t f_attributes; uuid_t f_uuid; };
enum { ATTR_VOL_NAME=1, ATTR_VOL_CAPABILITIES=2, ATTR_VOL_ATTRIBUTES=4, ATTR_VOL_UUID=0x40000,
       BINDM_FORCE_ROOT=2, f_attributes=1, f_uuid=2 };
#define VFSATTR_IS_ACTIVE(v,bit) ((v)->active & (bit))
#define VFSATTR_SET_SUPPORTED(v,bit) ((v)->supported |= (bit))
#define major(dev) (((uint32_t)(dev)>>24)&255)
#define makedev(maj,minor) (((maj)<<24)|(minor))
static struct vfsstatfs *vfs_statfs(struct mount *mp) { return &mp->stats; }
static unsigned probes, collisions;
static struct mount occupied;
static struct mount *vfs_getvfs(fsid_t *candidate) {
    assert(candidate->val[1]==7 && major(candidate->val[0])==42);
    unsigned id=candidate->val[0]&0xffffff;
    assert(id>=0x100000 && id<0xf00000);
    return ++probes<=collisions ? &occupied : NULL;
}
@HELPERS@
static int32_t boot(const char *name, int native_bindfs_boot_mount, int assigned,
                    unsigned active, struct vfs_attr *vfap) {
    struct mount current={0}, *mp=&current;
    struct vfsstatfs *sp=&mp->stats;
    struct bind_mount flags={native_bindfs_boot_mount ? BINDM_FORCE_ROOT : 0}, *bind_mp=&flags;
    strcpy(sp->f_mntonname,name); sp->f_fsid.val[0]=makedev(42,assigned); sp->f_fsid.val[1]=7;
    memset(vfap,0,sizeof(*vfap)); vfap->active=active; probes=0;
    @MOUNT@
    @ATTRIBUTES@
    return sp->f_fsid.val[0];
}
int main(void) {
    const char *a="/System/Library/Extensions", *b="/System/Library/Example";
    struct vfs_attr first, again;
    int32_t id=boot(a,1,7,3,&first);
    assert(probes==1 && first.supported==3 && id!=makedev(42,7));
    assert(first.f_attributes.validattr.volattr & ATTR_VOL_UUID);
    assert(first.f_attributes.nativeattr.volattr & ATTR_VOL_UUID);
    assert((first.f_uuid[6]&0xf0)==0x50 && (first.f_uuid[8]&0xc0)==0x80);
    assert(boot(a,1,99,2,&again)==id && again.supported==2);
    assert(!memcmp(first.f_uuid,again.f_uuid,16));
    assert(boot(b,1,7,3,&again)!=id && memcmp(first.f_uuid,again.f_uuid,16));
    assert(boot(a,0,9,3,&again)==makedev(42,9) && !probes && again.supported==1);
    assert(!(again.f_attributes.validattr.volattr & ATTR_VOL_UUID));
    assert(boot("",1,9,3,&again)==makedev(42,9) && !probes && again.supported==1);
    collisions=1;
    assert(boot(a,1,7,0,&again)!=id && probes==2 && again.supported==0);
    collisions=1024;
    assert(boot(a,1,7,0,&again)==makedev(42,7) && probes==1024);
}
"""


# Exercise the actual patched lookup including the mount reference handoff.
VOLFS_TEST = r"""
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef unsigned long long ino64_t;
typedef int vfs_context_t;
typedef struct vnode { struct mount *mount; const char *name; } *vnode_t;
struct mount { unsigned mnt_flag; vnode_t mnt_vnodecovered; vnode_t item; int result, busy, calls; };
struct vfs_attr { struct { int capabilities[1], valid[1]; } f_capabilities; };
#define __static_testable static
#define TRUE 1
#define FALSE 0
#define NULLVP NULL
#define MNT_UNION 4
#define LK_NOWAIT 2
#define MAXPATHLEN 256
#define strtouq strtoull
#define VFSATTR_INIT(a) ((void)(a))
#define VFSATTR_WANTED(a,f) ((void)(a))
#define VFSATTR_IS_SUPPORTED(a,f) 0
#define vfs_getattr(mp,a,c) ENOTSUP
#define VOL_CAPABILITIES_FORMAT 0
#define VOL_CAP_FMT_VOL_GROUPS 1
static struct mount upper, lower;
static struct vnode visible={&upper,"/upper"},covered={&lower,"/lower"};
static int fail_busy, released;
static struct mount *mount_lookupby_volfsid(int id, int ref) {
    assert(ref && !upper.busy && !lower.busy);
    if (id!=100) return NULL;
    upper.busy=1;
    return &upper;
}
static void vfs_unbusy(struct mount *m) { assert(m->busy==1); m->busy=0; }
#if CONFIG_UNION_MOUNTS
static struct mount *vnode_mount(vnode_t node) { assert(upper.busy); return node->mount; }
static int vfs_busy(struct mount *m, int flags) {
    assert(!upper.busy && m==&lower && !lower.busy && flags==LK_NOWAIT);
    if (fail_busy) return EBUSY;
    m->busy=1; return 0;
}
#endif
static int VFS_VGET(struct mount *m, ino64_t id, vnode_t *out, int ctx) {
    assert(ctx==42 && m->busy && (id==2 || id==4294967301ULL));
    ++m->calls;
    if (!m->result) *out=m->item;
    return m->result;
}
#define VFS_ROOT(m,v,c) VFS_VGET(m,2,v,c)
static int build_path(vnode_t node,char *buf,int size,int *n,int options,int ctx) {
    assert(!upper.busy && !lower.busy && size==MAXPATHLEN && !options && ctx==42);
    strcpy(buf,node->name); *n=(int)strlen(buf)+1; return 0;
}
static void vnode_put(vnode_t node) { assert(node); ++released; }
static size_t strlcat(char *dst,const char *src,size_t n) {
    assert(strlen(dst)+strlen(src)<n);
    return strlen(strcat(dst,src));
}
@LOOKUP@
static void reset(void) {
    upper=(struct mount){MNT_UNION,&covered,&visible,ENOENT,0,0};
    lower=(struct mount){0,NULL,&covered,0,0,0};
    fail_busy=released=0;
}
static void verify(const char *s,int error,vnode_t want,int calls) {
    char buf[MAXPATHLEN]={0};
    vnode_t result=&visible;
    assert(vfs_getrealpath_with_vp(s,buf,sizeof(buf),42,&result)==error);
    assert(result==want && !upper.busy && !lower.busy && lower.calls==calls);
    if (want) assert(!strcmp(buf,want->name));
    if (released) assert(released==1 && !strcmp(buf,"/lower/file"));
}
int main(void) {
    const char *id="100/4294967301";
    reset(); verify("999/17",EINVAL,NULL,0);
    reset(); upper.result=0; verify(id,0,&visible,0);
    reset(); upper.result=0; verify("100/@",0,&visible,0);
    reset(); upper.result=EACCES; verify(id,EACCES,NULL,0);
    reset(); upper.mnt_flag=0; verify(id,ENOENT,NULL,0);
    reset(); upper.mnt_vnodecovered=NULL; verify(id,ENOENT,NULL,0);
#if CONFIG_UNION_MOUNTS
    reset(); verify(id,0,&covered,1);
    reset(); verify("100/4294967301/file",0,NULL,1); assert(released==1);
    reset(); fail_busy=1; verify(id,ENOENT,NULL,0);
    reset(); lower.result=EIO; verify(id,EIO,NULL,1);
    reset(); lower.result=ENOENT; verify(id,ENOENT,NULL,1);
#else
    reset(); verify(id,ENOENT,NULL,0);
#endif
}
"""


class AppCompatibility(unittest.TestCase):
    def test_board_order(self):
        series = (PLATFORM / "series").read_text().splitlines()
        for patch in (PIPE, MIRROR, VOLFS):
            self.assertEqual(series.count(patch.name), 1)
        board = (ROOT / "board.toml").read_text()
        self.assertLess(board.index("os:patches/xnu/series"), board.index("device:patches/xnu/platform/series"))
        self.assertLess(board.index("device:patches/xnu/platform/series"), board.index("device:patches/xnu/gpu-abi/series"))

    def prepare(self, tmp, target, base_hash, prerequisite, patch_hash):
        if not all((CACHE / name).is_file() for name in ("xnu.tar.gz", "framework.tar.gz")):
            self.skipTest("pinned XNU / UniXNU source archives not cached")
        source = tmp / target
        source.parent.mkdir(parents=True)
        source.write_bytes(archived("xnu.tar.gz", "xnu-" + LOCK["xnu_commit"], target, base_hash))
        apply(tmp, target, archived("framework.tar.gz", "UniXNU-" + LOCK["unixnu"]["commit"],
                                    "patches/xnu-12377/" + prerequisite, patch_hash))
        return source

    def test_pipe2_abi(self):
        target = "bsd/kern/sys_pipe.c"

        def implementation(src, name):
            text = src.read_text()
            start = text.index("int\npipe2(proc_t ")
            return text[start:text.index("\n}", start)+2].replace("pipe2(", name+"(", 1)

        with tempfile.TemporaryDirectory() as path:
            tmp = Path(path)
            src = self.prepare(tmp, target, "51dfde3a22b6b64316cbed6c4099f30b99e1e056522798e45cab6cf982c749d3",
                               "darwin26-syscalls.patch",
                               "dfe21bb568b995aa2074b1a7db0c7dcc290cc7459d2b7a1814e2ab06996fab85")
            before = implementation(src, "before")
            apply(tmp, target, PIPE.read_bytes().replace(b"\r\n", b"\n"))
            # Identical to applying UniXNU 1fdfbc52's Darwin 26 patch to the pinned XNU.
            self.assertEqual(sha256(src.read_bytes()).hexdigest(),
                             "56397678ca5d8b77965fbad112c692a96f900d71b225cebf087baaf738c54e4b")
            run_c(tmp, PIPE_TEST.replace("@BEFORE@", before).replace("@AFTER@", implementation(src, "after")))

    def test_volfs_covered_system_apps(self):
        target = "bsd/vfs/vfs_lookup.c"
        with tempfile.TemporaryDirectory() as path:
            tmp = Path(path)
            src = self.prepare(tmp, target, "7060ff859ec9d2938d87d88fc4fd1b560aeaa176ddbb0878e8c244c367eaae53",
                               "native-lookup-trace.patch",
                               "056421b3f1b31034d6301f0a17cda78d675f726b3ad02d468ea5c0fddbd6f30d")
            # Replay the remaining four touching patches from the R17 kernel input manifest.
            base = "UniXNU-" + LOCK["unixnu"]["commit"] + "/"
            family = "patches/xnu-12377/"
            os_dir = "profiles/os/macos-27.3-26C5035r/" + family
            with tarfile.open(CACHE / "framework.tar.gz") as framework:
                for patch in (family + "native-union-lower-directory.patch",
                              os_dir + "macos-owner-data-firmlinks.patch",
                              os_dir + "macos-droidvm-k27-parity.patch",
                              os_dir + "vfs-union-below-walk.patch"):
                    apply(tmp, target, framework.extractfile(base + patch).read())
            self.assertEqual(sha256(src.read_bytes()).hexdigest(),
                             "0ba7a2cd8c97c535f4cfab433199094e8d28c05e5b7fbb78b9d1a1be51384af6")
            apply(tmp, target, VOLFS.read_bytes().replace(b"\r\n", b"\n"))
            text = src.read_text()
            self.assertIn("if (ndp->ni_vp != volfs_vp)", text)
            start = text.index("__static_testable int\nvfs_getrealpath_with_vp(")
            lookup = text[start:text.index("\n}", start)+2]
            for union in (0, 1):
                with self.subTest(union=union):
                    run_c(tmp, f"#define CONFIG_UNION_MOUNTS {union}\n" + VOLFS_TEST.replace("@LOOKUP@", lookup))

    def test_boot_mirror_identity(self):
        target = "bsd/miscfs/bindfs/bind_vfsops.c"
        with tempfile.TemporaryDirectory() as path:
            tmp = Path(path)
            src = self.prepare(tmp, target, "8075b3ef4451dbe0b01973690063c4417f55e7a8a6d09ee4c41d0248782d6b04",
                               "zzy-native-gpu-addon-mount.patch",
                               "1483202946d5e5b4e8d4e7e5f96f25a84ddf6ed5c385930a3792e4e50b3b21bf")
            apply(tmp, target, MIRROR.read_bytes().replace(b"\r\n", b"\n"))
            follow = ROOT / "patches/xnu/gpu-abi/0003-tb710fu-bindfs-rootless-label.patch"
            apply(tmp, target, follow.read_bytes().replace(b"\r\n", b"\n"))
            text = src.read_text()
            helpers = text[text.index("static uint64_t\nbindfs_fnv1a64"):text.index("#define BINDFS_ENTITLEMENT")]
            mount = text[text.index("if (native_bindfs_boot_mount)", text.index("sp->f_blocks = blocks;")):
                         text.index("sp->f_bfree  = bfree;")]
            attrs = text[text.index("if (VFSATTR_IS_ACTIVE(vfap, f_attributes))"):
                         text.index("if (VFSATTR_IS_ACTIVE(vfap, f_vol_name))")]
            run_c(tmp, MIRROR_TEST.replace("@HELPERS@", helpers).replace("@MOUNT@", mount)
                  .replace("@ATTRIBUTES@", attrs))


if __name__ == "__main__":
    unittest.main()
