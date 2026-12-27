"""Replay diskutil and unified-log shapes without touching a user's account."""
import os
from pathlib import Path
import subprocess
import unittest


SCRIPT = Path(__file__).with_name("check-tb710fu-password-change.sh")
FIXTURES = r'''
stat() { echo desktop; }
id() { echo "staff admin"; }
diskutil() {
    case "$1 $2 $3" in
        'info -plist /System/Volumes/Data') echo volume ;;
        'apfs list -plist') echo containers ;;
        'info -plist disk1') echo disk ;;
        *) return 1 ;;
    esac
}
plutil() {
    read -r input
    case "$input $2" in
        'volume DeviceIdentifier') echo disk2s1 ;;
        'containers Containers.0.ContainerReference') echo disk2 ;;
        'containers Containers.0.Volumes.0.DeviceIdentifier') echo disk2s1 ;;
        'containers Containers.0.PhysicalStores.0.DeviceIdentifier') echo disk1 ;;
        'disk Internal') echo "$internal" ;;
        'disk BusProtocol') echo "$bus" ;;
        'disk VirtualOrPhysical') [ -n "$media" ] && echo "$media" ;;
        *) return 1 ;;
    esac
}
ioreg() { printf '"BSD Name" = "%s"\n' "$node"; }
sample_log() {
    case "$*" in
        *'--last boot'*'process == "kernel.development"'*'range in nx keybag'*'UR_ADD_UPDATE_SET'*)
            echo "log[7] $*"
            echo "other[0:366] apfs_keybag_create:3781: failed to add apfs unlock records range in nx keybag, err = 6"
            echo "kernel[0:366] apfs_keybag_create:3781: failed to add apfs unlock records range in nx keybag, err = 60"
            echo "opendirectoryd[142:366] UR_ADD_UPDATE_SET [ OP = 1, ret = 920 ]"
            if [ "$sample" = latest ]; then
                echo "kernel.development[0:366] (apfs) apfs_keybag_create:3781: failed to add apfs unlock records range in nx keybag, err = 6"
                echo "opendirectoryd[142:366] UR_ADD_UPDATE_SET [ OP = 1, ret = 92 ]"
            fi
            return 0 ;;
        *'--last 3m'*'--debug'*'process == "opendirectoryd"'*'ODRecordChangePassword'*'Access token exists and is already bound'*'process == "kernel.development"'*'apfs_keybag_init'*) ;;
        *) return 1 ;;
    esac
    # Query echoes, IDs and unrelated errors must not count.
    echo "log[7] $*"
    if [ "$sample" = expired ]; then
        echo "opendirectoryd[142:432a] ODRecordChangePassword failed"
        return 0
    fi
    if [ "$sample" = latest ]; then
        echo "kernel.development[0:399] apfs_keybag_init: failed to initialize volume keybag, err = 2"
        echo "opendirectoryd[142:399] Failed to get access token bind state during removal: 0xe00002e2"
        echo "kernel.development[0:366] apfs_keybag_init: failed to initialize volume keybag, err = 6"
        echo "kernel[0:366] apfs_keybag_init: err = 60"
        echo "kernel.development[0:366] failed to set unlock record, err = 6"
        echo "opendirectoryd[142:366] UR_ADD_UPDATE_SET [ OP = 1, ret = 92 ]"
        echo "opendirectoryd[142:366] Failed creating first unlock record: Failed to set unlock record: [92: Illegal byte sequence]"
        # Authentication can attempt enrollment before the single UI request.
        echo "opendirectoryd[142:300] Failed to create or bind access token: Access token exists and is already bound"
        echo "opendirectoryd[142:432a] ODRecordChangePassword request"
        echo "opendirectoryd[142:432a] AccountPolicy: Password change allowed."
        echo "opendirectoryd[142:432a] No unlock record exists"
        echo "opendirectoryd[142:432a] Failed to create or bind access token: Access token exists and is already bound"
        echo "opendirectoryd[142:432a] Failed creating first unlock record: Failed to create or bind access token"
        echo "opendirectoryd[142:432a] an error of 5103 'Failed to create first SEP credential' occurred"
        echo "opendirectoryd[142:432a] ODRecordChangePassword failed"
        return 0
    fi
    echo "opendirectoryd[5103:117] credential request"
    echo "opendirectoryd[10:117] credential error 15103"
    echo "opendirectoryd[10:117] Failed creating new AKS verifier (0xe00002c2)"
    echo "opendirectoryd[10:117] Failed creating new AKS verifier for sample (0xE00002C7)"
    echo "opendirectoryd[10:117] Failed creating first unlock record"
    echo "opendirectoryd[10:117] 5103 Failed to create first SEP credential"
    echo "opendirectoryd[142:367] Failed to get access token bind state during removal: 0xffffffff"
    echo "opendirectoryd[142:3a0] UR_ADD_UPDATE_SET [ OP = 1, ret = 92 ]"
    echo "opendirectoryd[142:3a0] Failed creating first unlock record: Failed to set unlock record: [92: Illegal byte sequence]"
    echo "opendirectoryd[142:3a0] Failed to set unlock record: [920: unrelated]"
    echo "opendirectoryd[140:6581] apfs_keybag_init: err = 2"
    echo "opendirectoryd[140:6581] apfs_keybag_init: err = 20"
    echo "opendirectoryd[140:6581] Failed to create or bind access token: failed to get bind state: 0xffffffff"
    echo "opendirectoryd[140:6581] Failed to get bind state: 0xffffffff0"
}
'''


class PasswordDiagnosticTests(unittest.TestCase):
    def replay(self, *, internal="true", bus="Disk Image", media="Virtual", node="disk1", sample="legacy"):
        source = SCRIPT.read_text(encoding="utf-8").replace("/usr/bin/log show", "sample_log show")
        result = subprocess.run(
            ["sh", "-s"], input=FIXTURES + source, text=True, capture_output=True,
            env=dict(os.environ, internal=internal, bus=bus, media=media, node=node, sample=sample),
            check=True,
        )
        self.assertEqual(result.stderr, "")
        return result.stdout.splitlines()

    def test_internal_native_store_and_error_counts(self):
        self.assertEqual(self.replay(), [
            "desktop_admin=yes",
            "data_store=internal_virtual",
            "last_3m parent_io=0 aks_fv=0 first_unlock=2 credential_5103=1 verifier_unsupported=1",
            "last_3m bind_state_ffffffff=1 removal_state_ffffffff=1 apfs_keybag_init_2=1 set_unlock_record_92=1",
            "last_3m change_requests=0 change_failures=0 policy_allowed=0 no_unlock_record=0 already_bound=0 removal_state_e00002e2=0 apfs_keybag_init_6=0",
            "last_boot nx_unlock_range_6=0 ur_add_update_set_92=0",
        ])

    def test_bound_token_after_failed_first_volume_record(self):
        self.assertEqual(self.replay(sample="latest")[2:], [
            "last_3m parent_io=0 aks_fv=0 first_unlock=2 credential_5103=1 verifier_unsupported=0",
            "last_3m bind_state_ffffffff=0 removal_state_ffffffff=0 apfs_keybag_init_2=1 set_unlock_record_92=1",
            "last_3m change_requests=1 change_failures=1 policy_allowed=1 no_unlock_record=1 already_bound=2 removal_state_e00002e2=1 apfs_keybag_init_6=1",
            "last_boot nx_unlock_range_6=1 ur_add_update_set_92=1",
        ])

    def test_failure_survives_expiration_of_request_and_policy_messages(self):
        self.assertIn("change_requests=0 change_failures=1 policy_allowed=0", self.replay(sample="expired")[4])

    def test_media_class_and_native_store_must_match(self):
        for override, expected in [
            (dict(internal="false"), "unexpected_transport"),
            (dict(media="Physical", bus="Virtual"), "unexpected_transport"),
            (dict(media=""), "unexpected_transport"),
            (dict(media="", bus="Virtual"), "internal_virtual"),
            (dict(node="disk11"), "outside_or_missing_NativeRamBlock"),
        ]:
            with self.subTest(**override):
                self.assertEqual(self.replay(**override)[1], "data_store=" + expected)


if __name__ == "__main__":
    unittest.main()
