"""Replay the board's Wi-Fi worker, power callbacks and channel choice off-device."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "drivers/Ath12kWifi"

HARNESS = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include "nw_abi.h"
struct ieee80211_channel { unsigned center_freq; };
struct cfg80211_scan_request { unsigned n_channels; ieee80211_channel *channels[2]; };
struct driver_available_event { unsigned version, flags, available; };
enum { kEvDriverAvailable = 55, kAssocFailed = 1 };
int gLock = 1, gIf = 1;
unsigned gAssocResult, completions;
bool radioPending;
int nw_wifi_scan_pending(void) { return radioPending; }
using thread_call_param_t = void *;
bool locked;
void publish_scan_done(bool updated = false) { assert(!locked && !updated); ++completions; }
bool gPower = true, gParked, gLinkSuppressed, gJoinPending, failResume, switchOff;
nw_wifi_status live{};
char events[64];
unsigned cursor;
void note(char event) { events[cursor++] = event; }
void post_event(unsigned code, const driver_available_event *ev, size_t bytes) {
  assert(code == 55 && bytes == sizeof(*ev) && ev->version == 1);
  note(ev->available ? 'A' : 'U');
}
void post_link_down(bool, int) { note('L'); }
void post_association_result() { note('J'); }
void lck_mtx_lock(int) { assert(!locked); locked = true; }
void lck_mtx_unlock(int) { assert(locked); locked = false; }
void log(int, const char*) {}
static unsigned parkCount, resumeCount;
static void wifi_phase(const char *stage, unsigned, unsigned) {
  if (!strcmp(stage, "park")) ++parkCount;
  if (!strcmp(stage, "resume")) ++resumeCount;
}
void nw_wifi_status_get(nw_wifi_status *s) { *s = live; }
void nw_wifi_power(int on) {
  if (!on && gPower) assert(cursor && events[cursor - 1] == 'U');
  live.state = on && !failResume ? NW_STA_IDLE : NW_STA_OFF;
}
void post_driver_available(bool);
void cancel_resume_notices();
int nw_wifi_step() {
  note(live.state == NW_STA_OFF ? '-' : '+');
  post_driver_available(true);  // stale scan callback in either power transition
  if (switchOff && live.state != NW_STA_OFF) {
    gPower = false;
    cancel_resume_notices();
  }
  return 0;
}
"""

CHECKS = r"""
static unsigned scan(unsigned expected) {
  ieee80211_channel low{2412}, high{5180};
  cfg80211_scan_request request{2, {&low, &high}};
  consume_resume_channel(prefer_resume_channel(&request));
  assert(request.n_channels == expected);
  return request.channels[0]->center_freq;
}
int main() {
  assert(scan(2) == 2412);
  live.state = NW_STA_UP; live.freq_mhz = 5180;
  lck_mtx_lock(gLock);
  gScanning = ScanAdmitting;
  on_scan_done();
  assert(gScanning == ScanEarlyDone && !completions);
  assert(!commit_scan_locked(ScanCached));
  lck_mtx_unlock(gLock);
  const auto oldTicket = reinterpret_cast<void *>(++gCacheTicket);
  on_scan_done(); // independent radio snapshot must not consume the deferred reply
  assert(!completions && gScanning == ScanCached);
  sheng_wifi_system_power(false);
  assert(completions == 1 && gScanning == ScanIdle);
  post_driver_available(true);  // stale scan completion during sleep
  assert(!strcmp(events, "UL-") && !sheng_wifi_resume_notify());
  assert(nw_cfg80211_take_resume_power() == 0);
  assert(scan(2) == 2412);      // a draining scan cannot take the wake hint
  sheng_wifi_system_power(true);
  assert(!strcmp(events, "UL-+A"));
  gScanning = ScanCached;
  const auto newTicket = reinterpret_cast<void *>(++gCacheTicket);
  cached_scan_done(nullptr, oldTicket);
  assert(completions == 1 && gScanning == ScanCached);
  cached_scan_done(nullptr, newTicket);
  cached_scan_done(nullptr, newTicket);
  assert(completions == 2 && gScanning == ScanIdle);
  gScanning = ScanRadio;
  cached_scan_done(nullptr, oldTicket);
  assert(completions == 2 && gScanning == ScanRadio);
  on_scan_done();
  assert(completions == 3 && gScanning == ScanIdle && !locked);
  lck_mtx_lock(gLock);
  gScanning = ScanAdmitting;
  on_scan_done();
  assert(commit_scan_locked(ScanRadio) && gScanning == ScanIdle);
  // An old completion before admission cannot consume the next scan.
  gScanning = ScanAdmitting;
  on_scan_done();
  radioPending = true;
  assert(!commit_scan_locked(ScanRadio) && gScanning == ScanRadio);
  on_scan_done();
  assert(completions == 3 && gScanning == ScanRadio);
  lck_mtx_unlock(gLock);
  radioPending = false;
  on_scan_done();
  assert(completions == 4 && gScanning == ScanIdle);
  lck_mtx_lock(gLock);
  gScanning = ScanAdmitting;
  assert(!commit_scan_locked(ScanIdle) && gScanning == ScanIdle);
  lck_mtx_unlock(gLock);
  assert(nw_cfg80211_take_resume_power() == 5180);
  assert(nw_cfg80211_take_resume_power() == 0);
  assert(scan(1) == 5180 && scan(2) == 2412);
  nw_wifi_resume_channel(2412);
  assert(nw_cfg80211_take_resume_power() == 2412);
  assert(scan(2) == 2412 && scan(2) == 2412);  // wake must still see 5 GHz
  assert(sheng_wifi_resume_notify());
  for (unsigned mode = 0; mode < 8; ++mode) {
    cursor = 0; memset(events, 0, sizeof(events));
    live.state = mode == 0 ? NW_STA_ASSOC : NW_STA_UP;
    live.freq_mhz = mode == 1 ? 5500 : 5180; // 5500 absent from the allowed list
    gPower = mode != 2;
    gLinkSuppressed = mode == 3;
    gJoinPending = mode == 4;
    failResume = mode == 5;
    switchOff = mode == 7;
    sheng_wifi_system_power(false);
    if (mode == 6) cancel_resume_notices();  // explicit disconnect
    sheng_wifi_system_power(true);
    if (mode == 2 || mode == 5 || mode == 7) {
      assert(!strchr(events, 'A') && live.state == NW_STA_OFF);
    }
    if (mode == 4) assert(strchr(events, 'J'));
    // A moved AP may still reconnect, but the scan must use the legal list.
    assert(nw_cfg80211_take_resume_power() == (mode == 1 ? 5500u : 0u));
    assert(scan(2) == 2412);
  }
  assert(parkCount && parkCount == resumeCount);
}
"""


SCAN_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include "nw_abi.h"
typedef uint8_t u8;
enum { NL80211_BAND_2GHZ, NL80211_BAND_5GHZ, NUM_NL80211_BANDS };
enum { IEEE80211_CHAN_DISABLED = 1, IEEE80211_CHAN_NO_20MHZ = 2,
       IEEE80211_CHAN_NO_IR = 4, IEEE80211_CHAN_RADAR = 8, IEEE80211_MAX_SSID_LEN = 32 };
struct ieee80211_channel { unsigned band, center_freq, flags; };
#include "../src/nw_scan_policy.h"
static struct ieee80211_channel list[] = {{0,2412}, {1,5180}, {1,5200}};
struct ieee80211_supported_band { unsigned n_channels, n_bitrates; struct ieee80211_channel *channels; };
static struct ieee80211_supported_band low = {1, 1, list}, high = {2, 1, list+1};
struct wiphy { unsigned max_scan_ssids, max_scan_ie_len; struct ieee80211_supported_band *bands[2]; };
struct cfg80211_ssid { u8 ssid_len, ssid[32]; };
struct cfg80211_scan_request {
  unsigned n_channels, n_ssids, rates[2], ie_len, scan_start;
  int tsf_report_link_id;
  u8 bssid[6], *ie;
  void *wdev;
  struct wiphy *wiphy;
  struct cfg80211_ssid *ssids;
  struct ieee80211_channel *channels[3];
};
struct cfg80211_scan_request_int { struct cfg80211_scan_request req; };
struct ops { bool scan; } ops = {true};
struct cfg80211_registered_device {
  struct wiphy wiphy; struct ops *ops; struct cfg80211_scan_request_int *scan_req; bool scan_msg;
} radio = {{1, 0, {&low, &high}}, &ops};
static struct { void *ieee80211_ptr; } net, *primary = &net;
enum { NW_CONTROL_ATTR_SCAN_SSIDS, NW_CONTROL_ATTR_SCAN_FREQUENCIES, NW_CONTROL_ATTR_IE };
struct nw_control_view { uint32_t mhz; };
static const u8 *nw_control_get(const struct nw_control_view *v, unsigned attr, size_t *size) {
  *size = attr == NW_CONTROL_ATTR_SCAN_FREQUENCIES && v->mhz ? 4 : 0;
  return (const u8 *)&v->mhz;
}
static struct ieee80211_channel *ieee80211_get_channel(struct wiphy *w, unsigned mhz) {
  for (unsigned i=0; i<3; i++) if (list[i].center_freq == mhz) return list+i;
  return NULL;
}
#define ieee80211_get_num_supported_channels(w) 3
#define get_unaligned_le32(p) (*(const uint32_t *)(p))
#define kzalloc(n,flags) calloc(1,n)
#define kfree free
#define eth_broadcast_addr(p) memset(p,255,6)
#define jiffies 1
#define lx_log(...) ((void)0)
#define dev_hold(dev) ((void)0)
#define nl80211_send_scan_start(...) (++starts)
static int sync_error, scan_error;
static unsigned syncs, calls, starts, replacement, expected;
static bool cancel;
static int sync_channels(struct wiphy *w) { ++syncs; return sync_error; }
static int (*reg_sync_hook)(struct wiphy *) = sync_channels;
static int cfg80211_scan(struct cfg80211_registered_device *dev) {
  const struct cfg80211_scan_request *r = &dev->scan_req->req;
  ++calls;
  assert(r->n_channels == (expected ? 1 : list[1].flags ? 2 : 3));
  assert(r->channels[0]->center_freq == (expected ? expected : 2412));
  if (cancel) nw_wifi_resume_channel(0);
  if (replacement) nw_wifi_resume_channel(replacement);
  cancel = false;
  replacement = 0;
  if (!scan_error) { free(dev->scan_req); dev->scan_req = NULL; } // accepted, no results
  return scan_error;
}
"""

SCAN_CHECKS = r"""
static void attempt(unsigned directed, unsigned want, int sync_rc, int scan_rc) {
  const struct nw_control_view view = {directed};
  unsigned synced = syncs, before = calls, sent = starts;
  sync_error = sync_rc; scan_error = scan_rc; expected = want;
  assert(scan(&radio, &view) == (sync_rc ? sync_rc : scan_rc));
  assert(syncs == synced + 1);
  assert(!radio.scan_req && calls == before + !sync_rc && starts == sent + (!sync_rc && !scan_rc));
}
int main(void) {
  nw_wifi_resume_channel(5180);
  attempt(0, 0, -EIO, 0);
  attempt(0, 5180, 0, -EBUSY);
  attempt(5200, 5200, 0, 0);
  attempt(0, 5180, 0, 0);
  attempt(0, 0, 0, 0);
  assert(nw_cfg80211_take_resume_power() == 5180 && !nw_cfg80211_take_resume_power());
  for (int rejected = 0; rejected < 2; ++rejected) {
    for (unsigned mode = 0; mode < 4; ++mode) {
      nw_wifi_resume_channel(5180);
      cancel = mode == 0 || mode == 3;
      unsigned next = replacement = mode == 0 ? 0 : mode == 1 ? 5200 : 5180;
      attempt(0, 5180, 0, rejected ? -EBUSY : 0);
      attempt(0, next, 0, 0);
      attempt(0, 0, 0, 0);
      assert(nw_cfg80211_take_resume_power() == next);
    }
  }
  nw_wifi_resume_channel(2412);
  attempt(0, 0, 0, 0);
  nw_wifi_resume_channel(5500); // outside the legal list
  attempt(0, 0, 0, 0);
  nw_wifi_resume_channel(5180);
  list[1].flags = IEEE80211_CHAN_DISABLED;
  const struct nw_control_view unavailable = {5180};
  unsigned before = syncs;
  assert(scan(&radio, &unavailable) == -EINVAL && syncs == before);
  list[1].flags = 0;
  attempt(0, 5180, 0, 0);
  nw_wifi_resume_channel(5180);
  list[1].flags = IEEE80211_CHAN_DISABLED;
  attempt(0, 0, -EIO, 0);
  list[1].flags = 0;
  attempt(0, 0, 0, 0);
}
"""


IDLE_HARNESS = r"""
#include <cassert>
#include <cstdint>
using event_t = void *;
using wait_result_t = int;
enum { THREAD_UNINT, THREAD_WAITING, THREAD_AWAKENED, THREAD_CONTINUE_NULL,
       kMillisecondScale };
uint64_t gWifiIdleEvent;
uint32_t gSleepGeneration;
unsigned blocked, cleared;
bool wakeDuringRegistration;
void wifiIdleWake();
void thread_wakeup(event_t e) { assert(e == &gWifiIdleEvent); }
int current_thread() { return 1; }
int assert_wait_timeout(event_t e, int, unsigned ms, int) {
  assert(e == &gWifiIdleEvent && (ms == 5 || ms == 100));
  if (wakeDuringRegistration) wifiIdleWake();
  return THREAD_WAITING;
}
void clear_wait(int, int) { ++cleared; }
void thread_block(int) { ++blocked; }
"""


class WifiWake(unittest.TestCase):
    def test_link_event_readback(self):
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiApple80211.cpp").read_text()
        self.assertIn("kLinkChangedEventData = 156", board)
        self.assertEqual(board.count("post_event(kEvLinkChanged,"), 1)
        self.assertEqual(board.count("publish_link_event("), 4)
        self.run_cpp([
            r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include "nw_abi.h"
enum { kLinkChangedEventData = 156 };
static int gLock;
static void lck_mtx_lock(int &) { assert(!gLock); ++gLock; }
static void lck_mtx_unlock(int &) { assert(gLock == 1); --gLock; }
static bool gPower=true, gAssocModern=true, gLinkSuppressed, gJoinPending;
static int gAssocResult, reads;
static nw_wifi_status station{};
void nw_wifi_status_get(nw_wifi_status *s) { ++reads; *s=station; }
static void cancel_resume_notices() {}
static void wifi_phase(const char*,int,int) {}
static void log(int,const char*,...) {}
""",
            board[board.index("// events\n"):board.index("struct channel {")],
            next(line for line in board.splitlines() if line.startswith("struct link_event ")),
            r"""
link_event last_link_event();
static char notices[64];
static int nnotices;
static void record(char ch) { assert(!gLock); notices[nnotices++]=ch; notices[nnotices]=0; }
static void post_link(bool up) {
  record(up?'U':'D');
  assert(!last_link_event().down==up);
  if (up) station.bssid[5]=99; // An event handler must not alter this join's snapshot.
}
static link_event posted{};
static void post_event(unsigned code, const void *data, size_t n) {
  assert(!gLock);
  const auto current=last_link_event();
  if (code == kEvLinkChanged) {
    record('L');
    assert(n == 32 && n == sizeof(posted));
    memcpy(&posted, data, n);
    assert(!memcmp(&posted,&current,n));
  } else if (code==kEvAssocDone) {
    record('A');
    if (gAssocModern) {
      const auto *e=static_cast<const assoc_event27 *>(data);
      assert(n==540 && e->has_result && e->result==unsigned(gAssocResult));
      if (gAssocResult==kAssocOk)
        assert(!current.down && current.rssi==-59 && e->attempts[0][5]==42);
    } else assert(!data && !n);
  } else {
    assert(code==kEvSsidChanged || code==kEvBssidChanged);
    assert(!memcmp(&posted,&current,sizeof(posted)));
    record(code==kEvSsidChanged?'S':'B');
  }
}
static int copy_out(link_event &rq, const void *data, size_t n) {
  assert(!gLock && n == sizeof(rq));
  memcpy(&rq, data, n);
  return 0;
}
""",
            board[board.index("void post_association_result("):board.index("void disconnect_user(")],
            board[board.index("void on_connect_done("):board.index("// Compare address setup")],
            "static int get(bool set, unsigned type, link_event &rq) {",
            board[board.index("if (!set && type == kLinkChangedEventData)"):board.index("  union Out {")],
            r"""
  return -1;
}
int main() {
  link_event event{};
  assert(!get(false, 156, event) && event.down);
  assert(get(true, 156, event) == -1);
  auto check = [&]() {
    assert(!get(false, 156, event) && !memcmp(&event, &posted, sizeof(event)));
  };
  link_event up{}; up.rssi = -67; up.noise = uint16_t(-95); up.snr = 28;
  publish_link_event(up); check(); assert(!event.down && event.rssi == -67);
  post_link_down(true, 34); check(); assert(event.down && event.involuntary && event.reason == 34);
  publish_link_event(up); check(); assert(!event.reason && !event.involuntary);
  post_link_down(false, 0); check(); assert(event.down && !event.involuntary && !event.reason);
  assert(!strcmp(notices,"LDLSBLDLSB"));
  station.state=NW_STA_UP; station.signal_dbm=-59; station.bssid[5]=42;
  gJoinPending=true; nnotices=0;
  on_connect_done(NW_RES_OK); check();
  assert(!strcmp(notices,"UALSB") && !gJoinPending && reads==1);
  assert(event.rssi==-59 && event.snr==36 && !event.down);
  nnotices=0; station.signal_dbm=-66; on_link_update(&station); check();
  assert(!strcmp(notices,"L") && event.rssi==-66);
  nnotices=0; on_link_lost(4); check();
  assert(!strcmp(notices,"DLSB") && event.down && event.reason==4);
  nnotices=0; on_connect_done(NW_RES_OK); check();
  assert(!strcmp(notices,"ULSB") && reads==2);
  // A timeout may be the first down notification after a prior association.
  // BSD, GET 156 and the join completion must then see the same state.
  station.state=NW_STA_IDLE; gJoinPending=true; nnotices=0;
  on_connect_done(NW_RES_TIMEOUT); check();
  assert(!strcmp(notices,"DALSB") && gAssocResult==kAssocTimeout && !gJoinPending);
  assert(event.down && !event.rssi && !event.reason);
  nnotices=0; post_link_down(true,4);
  station.state=NW_STA_IDLE; gJoinPending=true; nnotices=0;
  on_connect_done(NW_RES_OK); assert(gJoinPending && !nnotices);
  on_connect_done(NW_RES_TIMEOUT); check();
  assert(!strcmp(notices,"DA") && gAssocResult==kAssocTimeout && !gJoinPending);
  assert(event.down && event.involuntary && event.reason==4);
  gAssocModern=false; station.state=NW_STA_UP; gJoinPending=true; nnotices=0;
  on_connect_done(NW_RES_OK); assert(!strcmp(notices,"UALSB"));
  gLinkSuppressed=true; nnotices=0; on_connect_done(NW_RES_OK); on_link_update(&station);
  assert(!nnotices);
}
"""])

    def test_primary_station_properties_and_late_attach(self):
        net = (ROOT / "package/Tb710fuWifi/Tb710fuWifiNet.cpp").read_text()
        self.run_cpp([r"""
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cstring>
using IOOptionBits = unsigned;
using IOReturn = int;
using ifnet_t = void *;
constexpr int kIOReturnSuccess = 0, gIODTPlane = 9;
enum { TB710FU_WIFI_SET_SUBTYPE_VA, IFNET_SUBFAMILY_WIFI, kIfaceSlotAttachDLL,
       kIfaceSlotGetNamePrefix, kIfaceSlotGetUnitNumber, kIfaceSlotGetIfnet };
struct IORegistryEntry {
    unsigned writes = 0, releases = 0;
    uint8_t bytes[6]{};
    static IORegistryEntry *fromPath(const char *path, int plane);
    bool getProperty(const char *k) { assert(!strcmp(k, "mac-address-wifi0")); return writes; }
    void setProperty(const char *k, void *p, unsigned n) {
        assert(!getProperty(k) && n == 6); ++writes; memcpy(bytes, p, n);
    }
    void release() { ++releases; }
} chosen;
IORegistryEntry *IORegistryEntry::fromPath(const char *p, int plane) {
    assert(!strcmp(p, "/chosen") && plane == gIODTPlane); return &chosen;
}
struct IOService {
    bool builtin{}, primary{};
    void setProperty(const char *k, const char *) { assert(!strcmp(k, "IOInterfaceName")); }
    void setProperty(const char *k, bool v) {
        if (!strcmp(k, "IOBuiltin")) builtin = v;
        if (!strcmp(k, "IOPrimaryInterface")) primary = v;
    }
} iface;
struct Tb710fuWifiNetObj { void *iface; bool enabled; } controller{&iface, true};
auto *gActiveController = &controller;
uint8_t gRadioMac[6];
bool gHasRadioMac, gWifiLinkUp;
int starts, quality, status;
uint16_t unit;
void tb710fu_wifi_net_start() { ++starts; }
constexpr int IFF_RUNNING = 64;
bool held;
bool *gBsdLinkLock = &held;
void IOLockLock(bool *lock) { assert(!*lock); *lock = true; }
void IOLockUnlock(bool *lock) { assert(*lock); *lock = false; }
int ifnet_flags(ifnet_t) { return gWifiLinkUp ? IFF_RUNNING : 0; }
int ifnet_set_flags(ifnet_t, int, int) { assert(false); return 0; }
int ifnet_link_quality(ifnet_t) { assert(held); return quality; }
int ifnet_set_link_quality(ifnet_t p, int q) { assert(p == &iface); quality = q; return 0; }
template<class F> F familyFunc(int) { return [](void *, uint32_t) { return true; }; }
template<class F> F ifaceSlot(int s) {
    switch (s) {
    case kIfaceSlotAttachDLL: return reinterpret_cast<F>(+[](void *, unsigned, void *) { return status; });
    case kIfaceSlotGetNamePrefix: return reinterpret_cast<F>(+[](const void *) { return "en"; });
    case kIfaceSlotGetUnitNumber: return reinterpret_cast<F>(+[](const void *) { return unit; });
    default: assert(s == kIfaceSlotGetIfnet); return reinterpret_cast<F>(+[](const void *) -> void * { return &iface; });
    }
}
""", net[net.index("static void syncBsdLink("):net.index("void *wifi_createInterface(")],
            net[net.index('extern "C" void tb710fu_wifi_net_start_mac('):
                net.index('extern "C" void tb710fu_wifi_net_set_link(')], r"""
int main() {
    uint8_t station[6]{};
    tb710fu_wifi_net_start_mac(nullptr);
    tb710fu_wifi_net_start_mac(station);
    station[0] = 1;
    tb710fu_wifi_net_start_mac(station);
    assert(!chosen.writes);
    station[0] = 2; station[5] = 7;
    tb710fu_wifi_net_start_mac(station);
    assert(gHasRadioMac && !memcmp(station, chosen.bytes, 6));
    station[5] = 8;
    tb710fu_wifi_net_start_mac(station);
    assert(starts == 5 && chosen.writes == 1 && chosen.releases == 2 && chosen.bytes[5] == 7);
    status = -1;
    assert(iface_attachToDataLinkLayer(&iface, 0, nullptr) == -1 && !iface.primary);
    status = 0; unit = 1;
    assert(!iface_attachToDataLinkLayer(&iface, 0, nullptr) && !iface.primary && !quality);
    unit = 0; gWifiLinkUp = true;
    assert(!iface_attachToDataLinkLayer(&iface, 0, nullptr));
    assert(iface.builtin && iface.primary && quality == 100);
    gWifiLinkUp = false;
    assert(!iface_attachToDataLinkLayer(&iface, 0, nullptr) && quality == -2);
}
"""])

    def test_link_quality_on_disconnect_and_reenable(self):
        net = (ROOT / "package/Tb710fuWifi/Tb710fuWifiNet.cpp").read_text()
        self.run_cpp([
            r"""
#include <assert.h>
#include <stdint.h>
using ifnet_t = void *;
using IOReturn = int;
constexpr int kIOReturnSuccess = 0;
constexpr unsigned kSlotSetLinkStatus = 310, kIfaceSlotGetIfnet = 307;
constexpr uint32_t kIONetworkLinkValid = 1, kIONetworkLinkActive = 2;
struct Tb710fuWifiNetObj { void *iface; void *medium; bool enabled; };
static int iface, medium, network;
static Tb710fuWifiNetObj controller{&iface, &medium, false};
static auto *gActiveController = &controller;
static bool gLiveFamilyVtable = true, gLiveIfaceVtable = true, gWifiLinkUp;
static uint64_t gWifiLinkBaud;
static unsigned links, reports;
static uint32_t flags;
constexpr int IFF_RUNNING = 64;
static bool held, failQuality;
static bool *gBsdLinkLock = &held;
static int quality = -1, bsdFlags, flagWrites;
void IOLockLock(bool *lock) { assert(!*lock); *lock = true; }
void IOLockUnlock(bool *lock) { assert(*lock); *lock = false; }
int ifnet_flags(ifnet_t) { assert(held); return bsdFlags; }
int ifnet_set_flags(ifnet_t, int bits, int mask) {
    assert(held && mask == IFF_RUNNING);
    ++flagWrites; bsdFlags = (bsdFlags & ~mask) | bits; return 0;
}
int ifnet_link_quality(ifnet_t) { assert(held); return quality; }
static bool set_link(void *obj, uint32_t value, const void *, uint64_t, void *) {
    assert(obj == &controller);
    flags = value;
    ++links;
    return true;
}
static ifnet_t get_ifnet(const void *obj) {
    assert(obj == &iface);
    return &network;
}
template<class Fn> Fn familySlot(unsigned slot) {
    assert(slot == kSlotSetLinkStatus);
    return set_link;
}
template<class Fn> Fn ifaceSlot(unsigned slot) {
    assert(slot == kIfaceSlotGetIfnet);
    return get_ifnet;
}
static int ifnet_set_link_quality(ifnet_t ifp, int value) {
    assert(held && ifp == &network);
    if (failQuality) return 6; // ENXIO until BSD attachment completes.
    quality = value;
    ++reports;
    return 0;
}
""",
            net[net.index("static void syncBsdLink("):net.index("static void publishWifiAddress(")],
            net[net.index("void applyLink("):net.index("uint32_t wifi_outputPacket(")],
            net[net.index('extern "C" void tb710fu_wifi_net_set_link('):
                net.index('extern "C" void tb710fu_wifi_net_rx(')],
            net[net.index('extern "C" void sheng_ethernet_wifi_link('):
                net.index('extern "C" ifnet_t sheng_ethernet_ifnet(')],
            r"""
static void expect(unsigned count, bool active, unsigned qualityWrites = 0) {
    assert(links == count && reports == (qualityWrites ? qualityWrites : count));
    assert(!held && bool(bsdFlags & IFF_RUNNING) == active);
    assert(flags & kIONetworkLinkValid);
    assert(bool(flags & kIONetworkLinkActive) == active);
    // XNU's minimally viable through good range, without choosing an RSSI tier.
    assert(active ? (quality >= 20 && quality <= 100) : quality == -2);
}
int main() {
    wifi_enable(&controller, nullptr);
    expect(1, false);
    sheng_ethernet_wifi_link(true);
    expect(2, true);
    sheng_ethernet_wifi_link(false);
    expect(3, false);
    tb710fu_wifi_net_set_link(1, 0);
    expect(4, true);
    wifi_disable(&controller, nullptr);
    expect(5, false);
    wifi_enable(&controller, nullptr);
    expect(6, true);
    wifi_disable(&controller, nullptr);
    expect(7, false);
    sheng_ethernet_wifi_link(false);
    expect(7, false);
    wifi_enable(&controller, nullptr);
    expect(8, false, 7); // Re-enable while down, quality already OFF.
    sheng_ethernet_wifi_link(true);
    expect(9, true, 8);
    const int initialWrites = flagWrites;
    quality = -1; failQuality = true;
    tb710fu_wifi_sync_bsd_link(&network);
    assert(quality == -1 && reports == 8);
    failQuality = false;
    tb710fu_wifi_sync_bsd_link(&network);
    assert(quality == 100 && reports == 9 && flagWrites == initialWrites);
    bsdFlags = 1;
    tb710fu_wifi_sync_bsd_link(&network);
    tb710fu_wifi_sync_bsd_link(&network);
    assert(bsdFlags == (IFF_RUNNING | 1) && flagWrites == initialWrites + 1);
    assert(reports == 9 && links == 9 && !held);
}
""",
        ])

    def test_pending_query_crosses_driver_symbol_boundary(self):
        # The kernel side calls this name directly. The Ath12k build renames
        # every external definition that is absent from the keep set.
        api = "int nw_wifi_scan_pending(void)"
        self.assertIn(api + ";", (MODULE / "include/nw_abi.h").read_text())
        body = (MODULE / "src/nw_mainline.c").read_text().split(api + " {", 1)[1].split("\n}", 1)[0]
        self.assertLess(body.index("lx_shared_spin_lock"), body.index("scan_waiting || scan_ack_pending"))
        self.assertLess(body.index("scan_ack_pending"), body.index("lx_shared_spin_unlock"))
        keep = (ROOT / "scripts/build-tb710fu-wifi.py").read_text().split("keep = {", 1)[1].split("}", 1)[0]
        self.assertIn("'_nw_wifi_scan_pending'", keep)

    def test_scan_admission_serializes_rejection_before_coalescing(self):
        source = (ROOT / "package/Tb710fuWifi/Tb710fuWifiApple80211.cpp").read_text()
        scan = source.split("case kScanReq: case kScanReqMultiple: {", 1)[1].split("case kAssociate:", 1)[0]
        lock = scan.index("lck_mtx_lock(gLock);")
        reserve = scan.index("__atomic_compare_exchange_n(&gScanning, &expected, ScanAdmitting")
        submit = scan.index("int result = nw_wifi_menu_scan_frequencies")
        commit = scan.index("commit_scan_locked(delayed ? ScanCached : (result ? ScanIdle : ScanRadio))")
        schedule = scan.index("thread_call_enter1_delayed")
        release = scan.index("lck_mtx_unlock(gLock);", submit)
        self.assertLess(scan.index("scanType == kScanTypeCached"), lock)
        self.assertLess(lock, reserve)
        self.assertIn("radio_parked()", scan[lock:reserve])
        self.assertIn('lck_mtx_unlock(gLock);\n        wifi_phase("coalesced", st.scan_seq, 0);'
                      '\n        return 0;', scan[reserve:submit])
        self.assertTrue(reserve < submit < commit < schedule < release)
        self.assertLess(release, scan.index("publish_scan_done(early == CacheUpdated)"))
        self.assertIn("++gCacheTicket", scan[schedule:release])
        worker = source.split("void on_scan_done(", 1)[1].split("\n}", 1)[0]
        self.assertNotIn("lck_mtx_lock", worker)
        self.assertIn("state == ScanAdmitting || state == ScanEarlyDone", worker)
        self.assertIn("next = updated ? ScanEarlyRefresh : ScanEarlyDone", worker)
        self.assertIn("state == ScanRadio && nw_wifi_scan_pending()", worker)
        commit_code = source.split("ScanNotice commit_scan_locked(", 1)[1].split("\n}", 1)[0]
        self.assertLess(commit_code.index("__atomic_compare_exchange_n(&gScanning, &expected, armed,"),
                        commit_code.index("nw_wifi_scan_pending()"))
        timer = source.split("void cached_scan_done(", 1)[1].split("\n}", 1)[0]
        self.assertLess(timer.index("lck_mtx_lock(gLock)"), timer.index("gCacheTicket"))
        self.assertLess(timer.index("lck_mtx_unlock(gLock)"), timer.index("publish_scan_done(state == ScanCachedRefresh)"))
        self.assertEqual(source.count("&& cancel_scan_locked();"), 2)

    def test_wake_between_idle_poll_and_wait(self):
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiDriver.cpp").read_text()
        helpers = board[board.index("void wifiIdleWake(void)\n{"):
                        board.index("void wifiScanBackoffReset(void)\n{")]
        worker = board[board.index("uint64_t nextReport = pNow() + 15000ull;"):]
        # Replay the worker's actual event snapshot and wait around a simulated
        # idle result. Inject TX before and during XNU wait registration.
        start = worker.index("for (;;) {") + len("for (;;) {")
        wait = worker.index("wifiIdleWait(waitMs")
        park = worker.index("for (;;) {", worker.index("__atomic_store_n(&gSleepAck"))
        parked_wait = worker.index("wifiIdleWait(100", park)
        self.run_cpp([
            IDLE_HARNESS, helpers,
            "void iteration(bool tx) {",
            worker[start:worker.index("if (request & 1u)")],
            "assert(!(request & 1u)); unsigned waitMs = 5; if (tx) wifiIdleWake();",
            worker[wait:worker.index(";", wait) + 1],
            "}",
            # Resume after the standby generation check, just before waiting.
            "void resume() { const uint32_t request = 1; gSleepGeneration = request;",
            worker[park:parked_wait],
            "++gSleepGeneration; wifiIdleWake();",
            worker[parked_wait:worker.index("}", parked_wait) + 1],
            "}",
            r"""
int main() {
  iteration(true);
  assert(!blocked);
  wakeDuringRegistration = true;
  unsigned before = cleared;
  iteration(false);
  assert(!blocked && cleared == before + 1);
  wakeDuringRegistration = false;
  resume();
  assert(gSleepGeneration == 2 && !blocked);
  iteration(false);
  assert(blocked == 1);
}
""",
        ])

    def test_window_control(self):
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiApple80211.cpp").read_text()
        startup = board.split('extern "C" void sheng_wifi_net_start(', 1)[1]
        self.assertLess(startup.index("if (gGrp) return;"), startup.index("register_wifi_window();"))
        self.assertEqual(startup.count("register_wifi_window();"), 1)
        self.run_cpp([r"""
#include <cassert>
#include <cstdint>
#include <cerrno>
#include <cstring>
struct sysctl_req { void *newptr; int seconds; int error; };
struct sysctl_oid {
  int *oid_parent;
  int oid_number, oid_kind;
  const char *oid_name, *oid_fmt, *oid_descr;
  int (*oid_handler)(sysctl_oid *, void *, int, sysctl_req *);
  int oid_version;
};
enum { OID_AUTO=-1, CTLTYPE_INT=1, CTLFLAG_RW=2, CTLFLAG_LOCKED=4, CTLFLAG_OID2=8, SYSCTL_OID_VERSION=1 };
static int sysctl__kern_children;
static sysctl_oid *registered;
static unsigned registrations;
static void sysctl_register_oid(sysctl_oid *oid) { ++registrations; registered=oid; }
static int sysctl_handle_int(sysctl_oid *, int *v, int, sysctl_req *r) {
  if (r->newptr) *v = r->seconds; else r->seconds = *v;
  return r->error;
}
static unsigned ticks, emitted, ms, now = 101;
static unsigned long long wifi_time_ms() { ++ticks; return now; }
static unsigned armTime;
static void record(const char *, unsigned arm, unsigned t, const char *, unsigned, unsigned) {
  ++emitted; armTime = arm; ms = t;
}
#define printf record
#define SHENG_WIFI_ETHERNET 1
static void *gIf, *gGrp, *gLock;
static uint8_t gMac[6];
enum { LCK_GRP_ATTR_NULL, LCK_ATTR_NULL };
static void *lck_grp_alloc_init(const char *, int) { return &gGrp; }
static void *lck_mtx_alloc_init(void *, int) { return &gLock; }
""", board[board.index("// Active only for an explicit"):board.index("struct apple80211req {")],
        'extern "C" void sheng_wifi_net_start(' + startup.split("gCachedScan = thread_call_allocate", 1)[0] + '}',
        r"""
int main() {
  uint8_t first[6] = {2}, second[6] = {4};
  sheng_wifi_net_start(first);
  sheng_wifi_net_start(second);
  assert(registrations == 1 && gMac[0] == 2 && gGrp && !gIf);
  assert(registered && registered->oid_parent == &sysctl__kern_children);
  assert(!strcmp(registered->oid_name, "tb710fu_wifi_window"));
  assert(registered->oid_kind == (CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED | CTLFLAG_OID2));
  wifi_phase("park", 0, 0);
  assert(!ticks && !emitted);
  sysctl_req r = {&r, 1, 0};
  auto control = [&]() { return registered->oid_handler(registered, nullptr, 0, &r); };
  assert(!control() && emitted == 1 && !ms && armTime == now);
  now += 999;
  r.newptr = nullptr;
  assert(!control() && r.seconds == 1);
  wifi_phase("resume", 0, 0);
  assert(emitted == 2 && ms == 999 && armTime == 101);
  ++now;
  wifi_phase("resume", 0, 0);
  assert(!wifiWindow && emitted == 2 && !control() && !r.seconds);
  r.newptr = &r; r.seconds = 900; r.error = EPERM;
  assert(control() == EPERM && !wifiWindow);
  r.error = 0;
  assert(!control() && emitted == 3 && armTime == now && now != 101);
  auto saved = wifiWindow;
  r.seconds = 901; assert(control() == EINVAL && saved == wifiWindow);
  r.seconds = -1; assert(control() == EINVAL && saved == wifiWindow);
  r.seconds = 0; assert(!control() && !wifiWindow && emitted == 3);
}
"""])

    def test_power_order_and_first_scan(self):
        board = (ROOT / "package/Tb710fuWifi/Tb710fuWifiApple80211.cpp").read_text()
        cfg = (MODULE / "src/nw_cfg80211_control.c").read_text()
        parts = [
            HARNESS,
            cfg[cfg.index("static uint64_t resume_channel;"):cfg.index("struct bss_snapshot {")],
            board[board.index("bool radio_parked()"):board.index("unsigned gPowerReads;")],
            board[board.index("unsigned gDriverAvailableScans;"):board.index("// link state for")],
            board[board.index("enum MenuScanState : unsigned"):board.index("bool gUserJoin;")],
            board[board.index("bool cancel_scan_locked()"):board.index("void on_connect_done(")],
            board[board.index('extern "C" void sheng_wifi_system_power('):],
            CHECKS,
        ]
        self.run_cpp(parts)

    def test_resume_scan_admission(self):
        cfg = (MODULE / "src/nw_cfg80211_control.c").read_text()
        self.run_cpp([
            SCAN_HARNESS,
            cfg[cfg.index("static uint64_t resume_channel;"):cfg.index("struct bss_snapshot {")],
            cfg[cfg.index("static int scan("):cfg.index("static int snapshot_build(")],
            SCAN_CHECKS,
        ], as_c=True)

    def run_cpp(self, parts, *, as_c=False):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / ("wifi-wake.c" if as_c else "wifi-wake.cpp")
            source.write_text("\n".join(parts))
            binary = source.with_suffix(".exe")
            language = ["-x", "c", "-std=c11"] if as_c else ["-std=c++17"]
            subprocess.run([*shlex.split(os.environ.get("CXX", "c++")),
                            *shlex.split(os.environ.get("CXXFLAGS", "")), *language,
                            "-I", str(MODULE / "include"), str(source), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
