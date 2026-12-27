#!/bin/sh
# Run as the desktop user after a single System Settings password change attempt.
# No password argument, account changes, log export or credential reads. This
# reports observations, never "success" based on the absence of an error.
set -u
if [ "$#" -ne 0 ]; then
    echo 'Run without arguments. Never supply a password.' >&2
    exit 2
fi

value() {
    printf '%s\n' "$1" | plutil -extract "$2" raw -o - - 2>/dev/null
}

check_storage() {
    data=$(diskutil info -plist /System/Volumes/Data 2>/dev/null) || return 1
    volume=$(value "$data" DeviceIdentifier) || return 1
    [ -n "$volume" ] || return 1
    # A synthesized APFS volume and its physical store have different BSD
    # names. Do not assume a disk number, or inspect the System volume by mistake.
    list=$(diskutil apfs list -plist 2>/dev/null) || return 1
    i=0
    while value "$list" "Containers.$i.ContainerReference" >/dev/null; do
        j=0
        while name=$(value "$list" "Containers.$i.Volumes.$j.DeviceIdentifier"); do
            if [ "$name" = "$volume" ]; then
                store=$(value "$list" "Containers.$i.PhysicalStores.0.DeviceIdentifier") || return 1
                if value "$list" "Containers.$i.PhysicalStores.1.DeviceIdentifier" >/dev/null; then
                    return 1
                fi
                printf '%s\n' "$store" | grep -Eq '^disk[0-9]+(s[0-9]+)*$' || return 1
                disk=$(diskutil info -plist "$store" 2>/dev/null) || return 1
                internal=$(value "$disk" Internal) || return 1
                bus=$(value "$disk" BusProtocol) || return 1
                # macOS 27.3 reports NativeRamBlock as a Disk Image on the bus.
                # The media classification is a separate property.
                media=$(value "$disk" VirtualOrPhysical) || media=''
                tree=$(ioreg -p IOService -r -c NativeRamBlock -l -w 0 2>/dev/null) || return 1
                if ! printf '%s\n' "$tree" | grep -Fq "\"BSD Name\" = \"$store\""; then
                    echo 'data_store=outside_or_missing_NativeRamBlock'
                elif [ "$internal" = true ] && {
                    [ "$media" = Virtual ] || { [ -z "$media" ] && [ "$bus" = Virtual ]; }
                }; then
                    echo 'data_store=internal_virtual'
                else
                    echo 'data_store=unexpected_transport'
                fi
                return 0
            fi
            j=$((j + 1))
        done
        i=$((i + 1))
    done
    return 1
}

# Use the live desktop session, not the group membership of sudo or an SSH user.
desktop=$(stat -f '%Su' /dev/console 2>/dev/null) || desktop=''
case "$desktop" in
    ''|root|loginwindow|_*) echo 'desktop_admin=unknown' ;;
    *)
        if groups=$(id -Gn "$desktop" 2>/dev/null); then
            case " $groups " in
                *' admin '*) echo 'desktop_admin=yes' ;;
                *) echo 'desktop_admin=no' ;;
            esac
        else
            echo 'desktop_admin=unknown'
        fi ;;
esac
check_storage || echo 'data_store=unknown'

# The log viewer can echo the predicate, including every error string below.
# Limit each family of events to its source. Never print raw messages.
predicate='(process == "opendirectoryd" AND (
    eventMessage CONTAINS[c] "Failed to get parent IO object" OR
    eventMessage CONTAINS[c] "Failed to get AKS FV options" OR
    eventMessage CONTAINS[c] "Failed creating new AKS verifier" OR
    eventMessage CONTAINS[c] "failed to get bind state" OR
    eventMessage CONTAINS[c] "Failed to get access token bind state during removal" OR
    eventMessage CONTAINS[c] "ODRecordChangePassword" OR
    eventMessage CONTAINS[c] "Password change allowed" OR
    eventMessage CONTAINS[c] "No unlock record exists" OR
    eventMessage CONTAINS[c] "Access token exists and is already bound" OR
    eventMessage CONTAINS[c] "apfs_keybag_init" OR
    eventMessage CONTAINS[c] "Failed to set unlock record" OR
    eventMessage CONTAINS[c] "Failed creating first unlock record" OR
    (eventMessage CONTAINS[c] "5103" AND eventMessage CONTAINS[c] "credential")
)) OR ((process == "kernel" OR process == "kernel.development") AND
    eventMessage CONTAINS[c] "apfs_keybag_init")'
if recent=$(/usr/bin/log show --last 3m --style compact --info --debug --predicate "$predicate" 2>/dev/null); then
    printf '%s\n' "$recent" | awk '
        # Remove timestamps and process/thread IDs before matching error codes.
        {
            s=tolower($0)
            od=sub(/^.*opendirectoryd\[[^]]*\][[:space:]:]*/, "", s)
            if (!od && !sub(/^.*kernel(\.development)?\[[^]]*\][[:space:]:]*/, "", s)) next
        }
        s ~ /apfs_keybag_init/ {
            if (s ~ /err[[:space:]]*=[[:space:]]*2([^0-9]|$)/) init_missing++
            if (s ~ /err[[:space:]]*=[[:space:]]*6([^0-9]|$)/) init_device++
            next
        }
        !od { next }
        # Request and policy messages may expire before the failure event.
        s ~ /odrecordchangepassword request/ { requests++ }
        s ~ /odrecordchangepassword failed/ { failures++ }
        s ~ /password change allowed/ { allowed++ }
        s ~ /no unlock record exists/ { missing++ }
        s ~ /access token exists and is already bound/ { bound++ }
        s ~ /failed to get parent io object/ { parent++ }
        s ~ /failed to get aks fv options/ { fv++ }
        s ~ /failed creating first unlock record/ { unlock++ }
        s ~ /failed creating new aks verifier/ && s ~ /0xe00002c7([^[:xdigit:]]|$)/ { unsupported++ }
        s ~ /failed to get bind state: 0xffffffff([^[:xdigit:]]|$)/ { bind_error++ }
        s ~ /failed to get access token bind state during removal: 0xffffffff([^[:xdigit:]]|$)/ { removal++ }
        s ~ /failed to get access token bind state during removal: 0xe00002e2([^[:xdigit:]]|$)/ { denied++ }
        # Only the directory-service result counts. The preceding APFS
        # UR_ADD_UPDATE_SET line describes the same request.
        s ~ /failed to set unlock record: \[92:/ { set_error++ }
        s ~ /(^|[^0-9])5103([^0-9]|$)/ && s ~ /credential/ { cred++ }
        END { printf "last_3m parent_io=%d aks_fv=%d first_unlock=%d credential_5103=%d verifier_unsupported=%d\n",
                     parent, fv, unlock, cred, unsupported
              printf "last_3m bind_state_ffffffff=%d removal_state_ffffffff=%d apfs_keybag_init_2=%d set_unlock_record_92=%d\n",
                     bind_error, removal, init_missing, set_error
              printf "last_3m change_requests=%d change_failures=%d policy_allowed=%d no_unlock_record=%d already_bound=%d removal_state_e00002e2=%d apfs_keybag_init_6=%d\n",
                     requests, failures, allowed, missing, bound, denied, init_device }'
else
    echo 'last_3m=unavailable'
fi

# The first write can fail during boot, before clock synchronization. The
# later UI request may stop at the bound token without reaching APFS again.
# NX errors can also come from other volumes. Keep the two counts separate.
boot_predicate='((process == "kernel" OR process == "kernel.development") AND
    eventMessage CONTAINS[c] "failed to add apfs unlock records range in nx keybag") OR
    (process == "opendirectoryd" AND eventMessage CONTAINS[c] "UR_ADD_UPDATE_SET")'
if startup=$(/usr/bin/log show --last boot --style compact --predicate "$boot_predicate" 2>/dev/null); then
    printf '%s\n' "$startup" | awk '
        { s=tolower($0) }
        s ~ /kernel(\.development)?\[[^]]*\].*apfs_keybag_create:.*failed to add apfs unlock records range in nx keybag, err = 6([^0-9]|$)/ { nx++ }
        s ~ /opendirectoryd\[[^]]*\].*ur_add_update_set.*ret = 92([^0-9]|$)/ { write_error++ }
        END { printf "last_boot nx_unlock_range_6=%d ur_add_update_set_92=%d\n", nx, write_error }'
else
    echo 'last_boot=unavailable'
fi
