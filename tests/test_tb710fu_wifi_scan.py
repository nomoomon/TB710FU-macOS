"""Replay the board's Apple80211 readers against a synthetic radio snapshot."""
import ast
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "drivers/Ath12kWifi"

REPLIES = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
using user_addr_t = uint8_t *;
static int copyout(const void *src, user_addr_t dst, size_t n) {
    memcpy(dst, src, n);
    return 0;
}
/* request and answer helpers */
static void check(int type, uint32_t length, uint32_t size, uint32_t expected) {
    // The outer room and incoming data exceed the short GET's requested capacity.
    constexpr unsigned kDataAt = 8, kDataMax = 16, kRequestAt = kDataAt + kDataMax;
    uint8_t input[kRequestAt + sizeof(apple80211req)];
    memset(input, 0xa5, sizeof input);
    const uint8_t src[] = {1, 2, 3, 4, 5, 6};
    const uint32_t state = 4;
    apple80211req rq{};
    rq.req_type = type;
    rq.req_len = length;
    rq.req_data = length ? input + kDataAt : nullptr;
    rq.req_kernel = 1;
    if (type == kState) assert(!answer_value(rq, state));
    else assert(!answer_bytes(rq, src, size));
    memcpy(input + kRequestAt, &rq, sizeof rq);
    /* user client reply */
    assert(bytes == expected);
    if (type == kState) assert(!memcmp(from, &state, bytes));
    else {
        assert(!memcmp(from, src, bytes));
        rq.req_kernel = 0;
        rq.req_len = length;
        assert(!answer_bytes(rq, src, size) && rq.req_len == size); // ioctl reports full size
    }
}
int main() {
    check(kSsid, 2, 5, 2);
    check(kBssid, 2, 6, 2);
    check(kSsid, 16, 5, 5);
    check(kBssid, 16, 6, 6);
    check(kSsid, 1, 0, 0);
    check(kState, 0, 0, 4);
}
"""

RADIO = r"""
#include <assert.h>
#include <errno.h>
#include <string.h>
#include "nw_abi.h"
using u8 = uint8_t;
using u32 = uint32_t;
using u64 = uint64_t;
constexpr unsigned ETH_ALEN = 6;
struct nw_wifi_stats nw_wifi_stats;
static bool boundary_lock;
static void lx_shared_spin_lock(bool *lock) { assert(!*lock); *lock = true; }
static void lx_shared_spin_unlock(bool *lock) { assert(*lock); *lock = false; }
static u64 ticks = 1000;
static u64 lx_boottime_ns() { return ticks * 1000000ULL; }
static u64 mach_continuous_time() { return lx_boottime_ns(); }
static void absolutetime_to_nanoseconds(u64 ns, u64 *value) { *value = ns; }
static bool ether_addr_equal(const u8 *a, const u8 *b) { return !memcmp(a, b, 6); }
static bool stopping;
static bool is_valid_ether_addr(const u8 *addr) { return addr[0] == 2; }
static void rcu_read_lock() {}
static void rcu_read_unlock() {}
#define rcu_dereference(x) (x)
#define min_t(type, a, b) ((type)(a) < (type)(b) ? (type)(a) : (type)(b))
struct ieee80211_channel { unsigned center_freq; };
struct element { u8 id, datalen, data[1]; };
struct cfg80211_bss_ies { size_t len; u8 data[6]; };
struct cfg80211_bss {
    ieee80211_channel *channel;
    u8 bssid[6];
    cfg80211_bss_ies *ies;
    unsigned capability, beacon_interval;
    u64 ts_boottime;
};
#define WLAN_EID_SSID 0
#define for_each_element_id(e, key, p, n) \
    for (size_t off=0; off+2<=(n) && off+2+(p)[off+1]<=(n); off+=2+(p)[off+1]) \
        if (((e)=reinterpret_cast<const element *>(&(p)[off]))->id==(key))
"""

BRIDGE = r"""
enum { kScanResult = 11, kBeaconScanCache = 390, kCurrentNetwork = 103 };
struct apple80211req { uint32_t req_len; scan_result *req_data; bool req_kernel; };
static int fault;
static int copyout(const void *data, scan_result *dest, size_t size) {
    assert(!boundary_lock);
    if (fault) {
        nw_bss_info other{};
        if (fault == 2) assert(nw_wifi_bss_next(0, &other) == 2);
        if (fault == 3) {
            nw_wifi_bss_rewind(0);
            assert(nw_wifi_bss_next(0, &other) == 1);
        }
        if (fault == 4) nw_wifi_bss_clear();
        if (fault == 5) assert(nw_wifi_bss_next(1, &other) == 1);
        fault = 0;
        return EFAULT;
    }
    memcpy(dest, data, size);
    return 0;
}
/* real copy_out */
static unsigned gResultsShown;
static unsigned page_errors;
static void wifi_phase(const char *phase, unsigned, unsigned) {
    assert(!boundary_lock);
    if (!strcmp(phase, "page_error")) ++page_errors;
}
static void log(int, const char *, ...) {}
static int get(int type, scan_result &record, uint32_t bytes = sizeof(scan_result), bool absent = false) {
    apple80211req rq{bytes, absent ? nullptr : &record, false};
    struct { scan_result res; } out{};
    nw_wifi_status st = status;
    switch (type) {
"""

CHECKS = r"""
    default: return EINVAL;
    }
}
int main() {
    static nw_bss_info rows[UI_BSS_MAX + 1];
    bss_count = rx_drops = 0;
    bsses = rows;
    scan_reader_expiry();
    scan_result r{};
    nw_wifi_bss_rewind(1);
    assert(get(kScanResult, r, 0) == EINVAL);
    assert(get(kScanResult, r, sizeof r, true) == EINVAL);
    assert(page_errors == 2);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 1);
    nw_wifi_bss_rewind(1);
    fault = 2;
    assert(get(kScanResult, r) == EFAULT);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 5);
    nw_wifi_bss_rewind(1);
    fault = 3;
    assert(get(kScanResult, r) == EFAULT);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 4);
    nw_wifi_bss_rewind(1);
    fault = 5;
    assert(get(kScanResult, r) == EFAULT && beacon_cursor == 1);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 1);
    nw_wifi_bss_rewind(1);
    fault = 1;
    assert(get(kBeaconScanCache, r) == EFAULT);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 1);
    assert(get(kBeaconScanCache, r) == 0 && r.bssid[5] == 1);
    rows[0].age_ms = 30000;
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 4);
    fault = 1;
    assert(get(kScanResult, r) == EFAULT);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 5);
    assert(get(kScanResult, r) == EIO);
    assert(get(kBeaconScanCache, r) == 0 && r.bssid[5] == 4);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 4);
    nw_wifi_bss_rewind(1);
    bss_held[0] = true;
    fault = 4;
    assert(get(kScanResult, r) == EFAULT && nw_wifi_bss_count() == 1);
    assert(get(kScanResult, r) == EIO); // clear invalidated the old reservation
    bss_held[0] = bss_clear_valid = false;
    assert(get(kScanResult, r, 1) == 0); // short but valid output still consumes the row
    assert(get(kScanResult, r) == EIO);

    // Same peer, with an old channel, a hidden beacon, and a named probe response.
    bss_count = 3;
    memset(rows, 0, sizeof rows);
    status.state = NW_STA_UP;
    status.freq_mhz = 5180;
    status.bw_code = NW_BW_80;
    status.signal_dbm = -57;
    status.ssid_len = 1;
    status.ssid[0] = 'A';
    status.bssid[0] = 2;
    status.bssid[5] = 1;
    for (int i = 0; i < 3; ++i) {
        auto &b = rows[i];
        memcpy(b.bssid, status.bssid, 6);
        b.freq_mhz = i ? 5180 : 2412;
        b.caps = 0x11;
        b.beacon_int = 100 + i;
        b.ie_len = 2; // zero-length SSID element
        if (i != 1) {
            b.ssid_len = b.ie[1] = 1;
            b.ssid[0] = b.ie[2] = 'A';
            b.ie_len++;
        }
    }
    assert(get(kCurrentNetwork, r) == 0 && r.beacon_interval == 102);
    assert(r.rssi == -57 && r.ch.channel == 36 && r.capability == 0x11);
    assert(r.ch.flags == (0x10 | 0x400));
    nw_wifi_bss_rewind(0);
    scan_result neighbor{};
    assert(!get(kScanResult, neighbor) && neighbor.ch.flags == (0x08 | 0x02));
    assert(!get(kScanResult, neighbor) && neighbor.ch.flags == (0x10 | 0x02));
    status.bw_code = NW_BW_UNKNOWN;
    assert(r.ssid_length == 1 && r.ssid[0] == 'A' && r.elements_length == 3);
    status.ssid[0] = 'B';
    assert(get(kCurrentNetwork, r) == ENOENT); // conflicting probe makes the hidden row ambiguous
    status.ssid[0] = 'A';
    bss_count = 2;
    assert(get(kCurrentNetwork, r) == 0 && r.beacon_interval == 101);
    assert(r.ssid_length == 1 && r.ssid[0] == 'A' && r.elements_length == 2);
    assert(!rows[1].ssid_len && !rows[1].ie[1]); // raw scan remains hidden
    bss_count = 1;
    assert(get(kCurrentNetwork, r) == ENOENT); // old frequency only
    rows[0].freq_mhz = 5180;
    status.ssid[0] = 'B';
    assert(get(kCurrentNetwork, r) == ENOENT);
    status.ssid[0] = 'A';
    status.bssid[5] = 2;
    assert(get(kCurrentNetwork, r) == ENOENT);
    status.bssid[5] = 1;
    status.state = NW_STA_IDLE;
    assert(get(kCurrentNetwork, r) == ENOENT);
    status.state = NW_STA_UP;
    bss_count = 0;
    assert(get(kCurrentNetwork, r) == ENOENT);

    // A matching association without a named probe is still a live peer.
    // Never expose it before authorization, to scan readers or after a conflict.
    ieee80211_channel ch{5180};
    cfg80211_bss_ies hidden{2,{0,0}};
    cfg80211_bss ap{&ch,{2,0,0,0,0,1},&hidden,0x31,101,0};
    status.state=NW_STA_KEYS;
    remember_association(&ap);
    assert(associated_valid && get(kCurrentNetwork,r)==ENOENT);
    status.state=NW_STA_UP;
    assert(!get(kCurrentNetwork,r) && r.capability==0x31 && r.beacon_interval==101);
    assert(r.ssid_length==1 && r.ssid[0]=='A' && !r.rate_count && !r.elements_length);
    assert(!nw_wifi_bss_count());
    bss_count=1; rows[0].age_ms=5;
    assert(!get(kCurrentNetwork,r) && r.capability==0x11);
    rows[0].ssid[0]='X';
    assert(get(kCurrentNetwork,r)==ENOENT);
    rows[0].ssid[0]='A'; rows[0].age_ms=0; bss_count=0;
    status.state=NW_STA_KEYS; associated_valid=false;
    ap.ies=nullptr; ch.center_freq=2412; remember_association(&ap);
    assert(!associated_valid);
    ch.center_freq=5180; remember_association(&ap);
    status.state=NW_STA_UP; assert(!get(kCurrentNetwork,r) && !r.elements_length);
    status.state=NW_STA_KEYS; associated_valid=false;
    cfg80211_bss_ies two_names{6,{0,1,'A',0,1,'X'}};
    ap.ies=&two_names; remember_association(&ap);
    assert(!associated_valid && hidden_ambiguous);
    status.state=NW_STA_UP; hidden_ambiguous=false;

    // A complete 380-byte prefix and an IE split by the 384-byte UI snapshot.
    bss_count = 1;
    auto &b = rows[0];
    const uint8_t rates[] = {1, 4, 0x82, 0x8b, 0x8c, 0xff, 50, 2, 48, 108, 50, 2, 96};
    memcpy(b.ie + 3, rates, sizeof rates);
    b.ie_len = 3 + sizeof rates;
    assert(get(kCurrentNetwork, r) == 0 && r.rate_count == 5 && r.elements_length == 13);
    assert(r.rates[0] == 1 && r.rates[1] == 5 && r.rates[2] == 6 &&
           r.rates[3] == 24 && r.rates[4] == 54 && !r.rates[5]);
    assert(get(kCurrentNetwork, r, offsetof(scan_result, elements)) == 0 &&
           r.elements_length == 0 && r.rate_count == 5 && r.rates[4] == 54);
    b.ie[3] = 50; b.ie[4] = 17;
    memset(b.ie + 5, 12, 17);
    b.ie_len = 22;
    assert(get(kCurrentNetwork, r) == 0 && r.rate_count == 15 && r.rates[14] == 6 &&
           r.ssid_length == 1 && r.ssid[0] == 'A');
    memset(b.ie + 3, 0, sizeof b.ie - 3);
    b.ie_len = sizeof b.ie;
    b.ie[3] = 1; b.ie[4] = 255;
    b.ie[260] = 2; b.ie[261] = 116;
    b.ie[378] = 3; b.ie[379] = 0;
    b.ie[380] = 4; b.ie[381] = 8;
    assert(get(kCurrentNetwork, r) == 0 && r.elements_length == 380 && !r.rate_count);
    assert(!memcmp(r.elements, b.ie, 380) && !r.elements[380]);
    assert(b.ie_len == 384 && b.ie[380] == 4 && b.ie[381] == 8);
    // Only the current-network reader sees the verified association. A
    // hidden beacon and a conflicting probe must not supply its IEs.
    auto &associated = rows[UI_BSS_MAX];
    associated = rows[0];
    associated.ie_len = 3;
    associated.caps = 0x31;
    associated_valid = true;
    associated_seen_ms = ticks - 13;
    assert(get(kCurrentNetwork, r) == 0 && r.capability == 0x11);
    rows[0].age_ms = 40;
    assert(get(kCurrentNetwork, r) == 0 && r.capability == 0x31);
    // Both ages include sleep. The old row is held while associated but
    // remains older after wake, until a real scan replaces it.
    const u64 saved_ticks = ticks, saved_snapshot = bss_snapshot_ms;
    ticks += 67000;
    nw_bss_info peer{};
    assert(!nw_wifi_bss_current(&peer) && peer.age_ms == 67013 && peer.caps == 0x31);
    bss_snapshot_ms = ticks;
    rows[0].age_ms = 0;
    assert(get(kCurrentNetwork, r) == 0 && r.capability == 0x11);
    ticks = saved_ticks;
    bss_snapshot_ms = saved_snapshot;
    bss_count = 0;
    assert(get(kCurrentNetwork, r) == 0 && r.capability == 0x31 && r.elements_length == 3);
    const nw_bss_info original = associated;
    memcpy(associated.ie + 3, rates, sizeof rates);
    associated.ie_len = 3 + sizeof rates;
    assert(get(kCurrentNetwork, r) == 0 && r.rate_count == 5 && r.rates[4] == 54);
    associated = original;
    assert(get(kCurrentNetwork, r) == 0 && r.rate_count == 0 && !r.rates[0]);
    assert(get(kScanResult, r) == EIO && get(kBeaconScanCache, r) == EIO);
    status.bssid[5]++;
    assert(get(kCurrentNetwork, r) == ENOENT);
    status.bssid[5]--;
    status.freq_mhz = 2412;
    assert(get(kCurrentNetwork, r) == ENOENT);
    status.freq_mhz = 5180;
    status.ssid[0] = 'B';
    assert(get(kCurrentNetwork, r) == ENOENT);
    status.ssid[0] = 'A';
    bss_count = 2;
    rows[0].ssid[0] = rows[0].ie[2] = 'B';
    assert(get(kCurrentNetwork, r) == 0 && r.capability == 0x31 && r.elements[2] == 'A');
    nw_wifi_bss_clear();
    assert(get(kCurrentNetwork, r) == 0 && r.capability == 0x31 && r.elements[2] == 'A');
    assert(nw_wifi_bss_count() == 1 && !rows[0].ssid_len);
    associated_valid = false;
    assert(get(kCurrentNetwork, r) == ENOENT);
    status.state = NW_STA_IDLE;
    assert(get(kCurrentNetwork, r) == ENOENT && !nw_wifi_bss_count());
    status.state = NW_STA_UP;
    hidden_ambiguous = bss_clear_valid = false;
    bss_count = 1;
    rows[0] = associated;
    rows[0].ie_len = sizeof rows[0].ie;
    const uint32_t start = offsetof(scan_result, elements);
    for (uint32_t room = 0; room <= 384; ++room) {
        const unsigned prefix = room >= 380 ? 380 : room >= 378 ? 378 :
                                room >= 260 ? 260 : room >= 3 ? 3 : 0;
        nw_wifi_bss_rewind(0);
        assert(get(kScanResult, r, start + room) == 0);
        assert(r.elements_length == prefix && !memcmp(r.elements, b.ie, prefix));
    }
    b.ie[381] = 2;
    nw_wifi_bss_rewind(1);
    assert(get(kBeaconScanCache, r) == 0 && r.elements_length == 384);
    scan_reader_clear();

    // cfg80211 still has a pre-clear row. At the next snapshot, only
    // observations made after the clear may return, including legitimate
    // hidden and same-name neighbors on different channels.
    ticks += 10;
    bss_snapshot_ms = ticks;
    bss_count = 4;
    memset(rows, 0, sizeof rows);
    for (unsigned i = 0; i < bss_count; ++i) {
        rows[i].bssid[5] = i + 1;
        rows[i].freq_mhz = i == 1 ? 2412 : 5180;
        rows[i].ssid_len = i == 3 ? 0 : 1;
        rows[i].ssid[0] = 'A';
        rows[i].age_ms = i ? 9 : 10;
    }
    nw_wifi_bss_rewind(1);
    assert(get(kScanResult, r) == 0 && r.ch.channel == 1 && r.ssid_length == 1);
    assert(get(kScanResult, r) == 0 && r.ch.channel == 36 && r.ssid_length == 1);
    assert(get(kScanResult, r) == 0 && r.bssid[5] == 4 && !r.ssid_length);
    assert(get(kScanResult, r) == EIO);
    assert(get(kBeaconScanCache, r) == 0 && r.bssid[5] == 2);
    nw_wifi_bss_clear();
    assert(get(kScanResult, r) == EIO && get(kBeaconScanCache, r) == EIO);
    assert(!boundary_lock);
}
"""


class WifiScan(unittest.TestCase):
    def test_user_client_reply_lengths(self):
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiApple80211.cpp").read_text()
        net = (ROOT / "package/Tb710fuWifi/Tb710fuWifiNet.cpp").read_text()
        helpers = (board[board.index("struct apple80211req {"):board.index("// The scan request's type field")]
                   + board[board.index("int copy_out("):board.index("int copy_in(")])
        start = net.index("if (!result && !set) {") + len("if (!result && !set) {")
        reply = net[start:net.index("if (IOMemoryDescriptor *out =", start)]
        self.compile_and_run(REPLIES.replace("/* request and answer helpers */", helpers)
                             .replace("/* user client reply */", reply))

    def test_bridge_exports(self):
        tree = ast.parse((ROOT / "scripts/build-tb710fu-wifi.py").read_text())
        build = next(fn for fn in tree.body if isinstance(fn, ast.FunctionDef)
                     and fn.name == "build_ath12k")
        keep = next(ast.literal_eval(node.value) for node in build.body
                    if isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "keep" for t in node.targets))
        self.assertTrue({"_nw_wifi_bss_clear", "_nw_wifi_bss_rewind", "_nw_wifi_bss_next",
                         "_nw_wifi_bss_current", "_nw_wifi_bss_reserve", "_nw_wifi_bss_retry"} <= keep)
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiApple80211.cpp").read_text()
        clear = board.split("case kScanCacheClear:", 1)[1].split("case kLocale:", 1)[0]
        self.assertIn("nw_wifi_bss_clear();", clear)
        self.assertNotIn("publish_scan_done", clear)
        self.assertNotIn("cancel_scan_locked", clear)

    def test_scan_records(self):
        driver = (DRIVER / "src/nw_mainline.c").read_text()
        runtime = (DRIVER / "tests/mainline_runtime_test.c").read_text()
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiApple80211.cpp").read_text()
        parts = [
            RADIO,
            driver[driver.index("#define UI_BSS_MAX"):driver.index("static spinlock_t boundary_lock")],
            driver[driver.index("static struct nw_wifi_status status;"):driver.index("static s64 sleep_lead_ms;")],
            driver[driver.index("#define JOIN_HINT_MAX_AGE_MS"):driver.index("struct ui_request {")],
            driver[driver.index("static u32 bss_age_ms("):driver.index("static s64 bss_clock_lead(")],
            driver[driver.index("static bool keep_cached_bss("):driver.index("static bool hint_channel_valid(")],
            driver[driver.index("static void remember_association("):driver.index("static void clear_peer_rate(")],
            driver[driver.index("int nw_wifi_bss_count("):driver.index("void nw_wifi_status_get(")],
            runtime[runtime.index("static void scan_reader_expiry("):runtime.index("static void scan_cache_expiry(")],
            board[board.index("struct channel {"):board.index("struct assoc_parameters {")],
            board[board.index("void fill_channel("):board.index("int copy_out(")],
            BRIDGE.replace("/* real copy_out */", board[board.index("int copy_out("):
                           board.index("// A get that gives no buffer")]),
            board[board.index("case kScanResult: case kBeaconScanCache:"):
                  board.index("default: return EOPNOTSUPP;", board.index("case kCurrentNetwork:"))],
            CHECKS,
        ]
        self.compile_and_run("\n".join(parts))

    def compile_and_run(self, code):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "scan.cpp"
            source.write_text(code)
            binary = source.with_suffix(".exe")
            subprocess.run([*shlex.split(os.environ.get("CXX", "c++")),
                            *shlex.split(os.environ.get("CXXFLAGS", "")), "-std=c++17",
                            "-I", str(DRIVER / "include"), str(source), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
