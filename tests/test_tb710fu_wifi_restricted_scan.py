"""Replay board scan completion and pinned 2.12 selection without a radio."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WIFI = ROOT / "drivers/Ath12kWifi"


def between(src, first, end):
    start = src.index(first)
    return src[start:src.index(end, start)]


def function(src, first):
    return between(src, first, "\n}") + "\n}\n"


def original_sources(*paths):
    lock = json.loads((WIFI / "tools/source-lock.json").read_text())["supplicant"]
    for directory in (WIFI / "deps", ROOT / ".work"):
        archive = directory / lock["archive"]
        if archive.exists():
            break
    else:
        raise unittest.SkipTest("requires the pinned local wpa_supplicant archive")
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == lock["sha256"]
    with tarfile.open(archive) as source:
        return [source.extractfile(lock["directory"] + "/" + path).read().decode()
                for path in paths]


# A and B have the same usable profile. Supply already sorted, matching BSS
# entries. The real upstream code picks a peer and decides whether to roam.
PREAMBLE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
enum { WPA_DISCONNECTED, WPA_AUTHENTICATING, WPA_ASSOCIATING, WPA_ASSOCIATED,
       WPA_COMPLETED, NORMAL_SCAN_REQ, MANUAL_SCAN_REQ, ETH_ALEN = 6 };
struct wpa_bss { u8 bssid[6], ssid[32]; size_t ssid_len; int last_update_idx, freq, level, snr, max_cw;
  unsigned int est_throughput; size_t ie_len, beacon_ie_len; };
struct wpa_ssid { u8 *ssid; size_t ssid_len; u8 bssid[6]; int bssid_set;
  int priority, mem_only_psk, psk_set, disabled; char *passphrase, *ext_psk; struct wpa_ssid *next; };
struct wpa_config { struct wpa_ssid *ssid, **pssid; size_t num_prio; };
struct wpa_supplicant {
  struct wpa_radio *radio;
  struct wpa_radio_work *scan_work;
  struct wpa_ssid *last_ssid;
  int own_scan_requested, roam_in_progress;
  void *scan_res_handler;
  struct wpa_ssid *current_ssid, *next_ssid;
  struct wpa_bss *current_bss, **last_scan_res;
  size_t last_scan_res_used;
  struct wpa_config *conf;
  int bssid_ignore, bssid_ignore_cleared, countermeasures, owe_transition_select;
  int wpa_state, reassociate, valid_links, mlo_assoc_link_id, signal_threshold;
  int suitable_network, own_disconnect_req, supp_pbc_active;
  int disconnected, scan_req, last_scan_req, own_scan_running, *manual_scan_freqs;
  unsigned assoc_freq;
  void *drv_priv;
  struct fake_ops { const char *name; } *driver;
  struct { u8 bssid[6]; } links[1];
  u8 bssid[6], pending_bssid[6];
};
struct wpa_signal_info { struct { int avg_beacon_signal, avg_signal; } data;
  int chanwidth, frequency, current_noise; };
static int attempts;
struct wpa_driver_capa { int max_scan_ssids; };
struct wpa_driver_scan_params { int *freqs, num_ssids, mac_addr_rand, p2p_probe, extra_ies_len;
  const void *extra_ies; struct { int ssid_len; u8 *ssid; } ssids[1]; };
struct nw_control_view { struct { unsigned operation, status; uint64_t generation; } header; };
struct nw_control_builder { int unused; };
union wpa_event_data { struct { int aborted; } scan_info; };
enum { NW_CONTROL_SCAN, NW_CONTROL_SCAN_REQUEST, NW_CONTROL_JOIN_REQUEST, NW_CONTROL_POWER_REQUEST,
       NW_CONTROL_DISCONNECT_REQUEST, NW_CONTROL_ASSOC_RESULT, NW_CONTROL_DISCONNECTED,
       NW_CONTROL_WIRELESS_EVENT, NW_CONTROL_SCAN_STARTED, NW_CONTROL_SCAN_DONE,
       NW_CONTROL_OK=0, EVENT_SCAN_STARTED, EVENT_SCAN_RESULTS, WPAS_MAX_SCAN_SSIDS=1, SSID_MAX_LEN=32 };
static int reject, read_error, notifications, seen, start_next;
#define os_memcmp memcmp
#define os_memcpy memcpy
#define os_memmove memmove
#define os_memset memset
#define os_strcmp strcmp
#define WPA_PUT_LE32(a,b) ((void)0)
#define sheng_begin(...) 0
#define nw_control_put(...) 0
#define sheng_invalid(...) (-1)
#define sheng_rpc(...) reject
#define nw_control_client_generation(...) ((void)0)
#define sheng_value(...) 0
#define nw_supplicant_request(...) reject
#define nw_control_get(...) NULL
#define sheng_span(...) NULL
#define nw_sheng_wireless_event(...) ((void)0)
#define CONFIG_DRIVER_SHENG 1
#define wpas_notify_scan_results(w) (++notifications)
#define wpas_notify_scan_done(w,v) (++seen)
#define wpa_dbg(...) ((void)0)
#define wpa_msg(...) ((void)0)
#define wpa_msg_ctrl(...) ((void)0)
#define wpa_scan_res_match(w,i,b,g,...) (g)
#define wnm_active_bss_trans_mgmt(...) 0
#define wnm_btm_reset(...) ((void)0)
#define wpa_bssid_ignore_clear(...) ((void)0)
#define wpas_notify_network_request(...) ((void)0)
#define wpa_supplicant_ctrl_req_to_string(...) NULL
#define wpas_send_ctrl_req(...) ((void)0)
#define wpas_driver_bss_selection(...) 0
#define wpa_bss_get(w,...) ((w)->current_bss)
#define wpa_bss_get_bssid(w,...) ((w)->current_bss)
#define wpa_bss_ie_ptr(...) NULL
#define wpas_ap_link_address(...) 0
#define wpa_drv_signal_poll(...) (-1)
#define wpas_channel_width_rssi_bump(...) 0
#define wpas_get_snr_signal_info(...) 0
#define wpas_get_est_throughput_from_bss_snr(...) 0
#define wpas_adjust_snr_by_chanwidth(a,b,c,d) (d)
#define is_6ghz_freq(...) 0
#define GREAT_SNR 30
#define wpas_evaluate_band_score(...) 1
#define ether_addr_equal(a,b) (!memcmp(a,b,6))
#define is_zero_ether_addr(a) ether_addr_equal(a,"\0\0\0\0\0")
#define wpa_supplicant_scard_init(...) 0
#define wpa_supplicant_req_new_scan(...) ((void)0)
#define wpa_supplicant_connect_ml_missing(...) 0
#define wpa_supplicant_rsn_preauth_scan_results(...) ((void)0)
#define wpa_supplicant_deauthenticate(...) assert(0)
#define wpa_supplicant_associate(w,b,s) do { assert((b)->freq == 5240); attempts++; } while(0)
"""

RUN = r"""
static void start(struct sheng_driver *d, int *freqs);
static int only_b[]={5240,0}, both[]={5240,5200,0};
static void wpa_supplicant_event(void *ctx, int type, union wpa_event_data *event)
{
  if (type == EVENT_SCAN_STARTED) return;
  assert(type == EVENT_SCAN_RESULTS);
  if (!read_error) process(ctx,event,1);
  if (start_next) {
    start_next=0;
    start(((struct wpa_supplicant *)ctx)->drv_priv,only_b);
  }
}
@EVENT@
static void emit(struct sheng_driver *d, unsigned operation, int status) {
  struct nw_control_view view = {{operation,status,d->generation}};
  sheng_event(d,&view);
}
static void start(struct sheng_driver *d, int *freqs) {
  struct wpa_supplicant *w=d->context;
  w->manual_scan_freqs=freqs;
  emit(d,NW_CONTROL_SCAN_REQUEST,0);
  struct wpa_driver_scan_params params={.freqs=freqs};
  assert(sheng_scan(d,&params)==reject);
}
int main(void) {
  struct wpa_bss a = {.bssid={2,1}, .freq=5200, .last_update_idx=1, .level=-78, .snr=14};
  struct wpa_bss b = {.bssid={2,2}, .freq=5240, .last_update_idx=2, .level=-35, .snr=55};
  struct wpa_bss *rows[] = {&b, &a};
  struct wpa_ssid profile = {.ssid=(u8 *)"test", .ssid_len=4}, *group=&profile;
  struct wpa_config conf = {&profile, &group, 1};
  struct wpa_supplicant w = {.conf=&conf, .current_ssid=group, .current_bss=&a,
    .wpa_state=WPA_COMPLETED, .last_scan_res=rows, .last_scan_res_used=1, .bssid={2,1}};
  assert(select_peer(&w)==1 && attempts==1);
  a.last_update_idx=2; w.last_scan_res_used=2;
  assert(select_peer(&w)==1 && attempts==2);
  rows[0]=&a; assert(select_peer(&w)==0 && attempts==2);
  puts("2.12: B alone and stronger B with A both request association, A alone stays");
  rows[0]=&b;
  struct sheng_driver d={.context=&w,.generation=1};
  struct fake_ops ops={"sheng"};
  w.driver=&ops; w.drv_priv=&d; w.assoc_freq=5200;
  w.scan_req=w.last_scan_req=MANUAL_SCAN_REQ; w.own_scan_running=1;
  enum { PARTIAL, INCLUDES_HOME, FULL, REASSOCIATE, DIFFERENT_AP, DIFFERENT_CHANNEL,
         LOST, NEW_ASSOC, INITIAL, AUTOMATIC, REFUSED, POWER, JOIN, LEAVE,
         GENERATION, FETCH_FAILED, ABORTED, ONLY_TARGET, RETURNED, BUSY, NEXT,
         EMPTY_FREQ, DIFFERENT_PLAN, STALE_DONE, RADIO_REFUSED, END };
  for(int mode=0;mode<END;mode++) {
    attempts=notifications=seen=read_error=reject=0;
    w.bssid[1]=1; w.assoc_freq=5200; w.reassociate=0;
    w.wpa_state=mode==INITIAL ? WPA_DISCONNECTED : WPA_COMPLETED;
    w.last_scan_req=mode==AUTOMATIC ? NORMAL_SCAN_REQ : MANUAL_SCAN_REQ;
    w.last_scan_res_used=mode==ONLY_TARGET ? 1 : 2;
    if(mode==EMPTY_FREQ) w.assoc_freq=0;
    if(mode==REFUSED) reject=-1;
    if(mode==DIFFERENT_PLAN || mode==RADIO_REFUSED) {
      w.manual_scan_freqs=only_b; emit(&d,NW_CONTROL_SCAN_REQUEST,0);
      struct wpa_driver_scan_params params={.freqs=mode==DIFFERENT_PLAN ? both : only_b};
      if(mode==RADIO_REFUSED) reject=-1;
      assert(sheng_scan(&d,&params)==reject);
    } else start(&d,mode==INCLUDES_HOME ? both : mode==FULL ? NULL : only_b);
    reject=0;
    if(mode==REASSOCIATE) w.reassociate=1;
    if(mode==DIFFERENT_AP) w.bssid[1]=3;
    if(mode==DIFFERENT_CHANNEL) w.assoc_freq=5180;
    if(mode==LOST) emit(&d,NW_CONTROL_DISCONNECTED,0);
    if(mode==NEW_ASSOC) emit(&d,NW_CONTROL_ASSOC_RESULT,0);
    if(mode==POWER) emit(&d,NW_CONTROL_POWER_REQUEST,0);
    if(mode==JOIN) emit(&d,NW_CONTROL_JOIN_REQUEST,0);
    if(mode==LEAVE) emit(&d,NW_CONTROL_DISCONNECT_REQUEST,0);
    if(mode==GENERATION || mode==BUSY) {
      struct nw_control_view change={{NW_CONTROL_SCAN_REQUEST,0,d.generation+(mode==GENERATION)}};
      reject=-1; sheng_event(&d,&change); reject=0;
    }
    if(mode==RETURNED) {
      w.assoc_freq=5180; emit(&d,NW_CONTROL_WIRELESS_EVENT,0);
      w.assoc_freq=5200; emit(&d,NW_CONTROL_WIRELESS_EVENT,0);
    }
    if(mode==STALE_DONE) {
      struct nw_control_view old={{NW_CONTROL_SCAN_DONE,0,d.generation-1}};
      sheng_event(&d,&old); assert(!notifications && d.survey.sent);
    }
    if(mode==FETCH_FAILED) read_error=1;
    if(mode==NEXT) start_next=1;
    emit(&d,NW_CONTROL_SCAN_DONE,mode==ABORTED);
    assert(notifications==!read_error && seen==!read_error);
    assert(attempts==(mode!=PARTIAL && mode!=FETCH_FAILED && mode!=ABORTED &&
                      mode!=ONLY_TARGET && mode!=BUSY && mode!=NEXT && mode!=STALE_DONE));
    if(mode==NEXT) {
      assert(d.survey.sent); emit(&d,NW_CONTROL_SCAN_DONE,0);
      assert(!attempts && notifications==2);
    }
    assert(!d.survey.mhz && !d.completing);
    read_error=0; attempts=0;
    start(&d,NULL); emit(&d,NW_CONTROL_SCAN_DONE,0);
    assert(attempts==1);
  }
  puts("Partial results still published, selection preserved for recovery and subsequent full scans");
  /* The initial/wake choice still uses the board's real T19 ordering hook. */
  struct wpa_bss low={.bssid={2,3},.freq=2412,.ssid="test",.ssid_len=4};
  memcpy(b.ssid,"test",4); b.ssid_len=4; rows[0]=&low; rows[1]=&b;
  w.last_scan_res_used=2; w.wpa_state=WPA_DISCONNECTED; attempts=0;
  start(&d,only_b); emit(&d,NW_CONTROL_SCAN_DONE,0);
  assert(rows[0]==&b && rows[1]==&low && attempts==1);
}
"""


class RestrictedScan(unittest.TestCase):
    def test_power_off_drops_unfinishable_scan(self):
        lists, header, core, scan = original_sources(
            "src/utils/list.h", "wpa_supplicant/wpa_supplicant_i.h",
            "wpa_supplicant/wpa_supplicant.c", "wpa_supplicant/scan.c")
        adapter = (WIFI / "userspace/driver_sheng.c").read_text()
        frontend = (WIFI / "userspace/nw_supplicant_frontend.c").read_text()
        self.assertNotIn(".abort_scan", adapter)
        # Real 2.12 work list, removal, deinit, disconnect and next-scan guard.
        # Simulate the worker starting a scan, the off event and command dispatch.
        src = PREAMBLE + between(adapter, "struct sheng_survey {", "static void sheng_drain(")
        src += r"""
#include <stddef.h>
#include <stdlib.h>
#undef nw_supplicant_request
#undef wpa_supplicant_deauthenticate
struct os_reltime { long sec, usec; };
enum { WPA_INACTIVE=40, NW_CONTROL_ATTR_OPERSTATE, NW_CONTROL_ATTR_FREQUENCY };
#define os_free free
#define radio_work_check_next(w) ((void)0)
#define wpa_supplicant_cancel_sched_scan(w) ((void)0)
#define wpa_supplicant_cancel_scan(w) ((void)0)
#define wpa_drv_abort_scan(...) (-1)
#define wpa_supplicant_deauthenticate(w,code) ((w)->wpa_state=WPA_DISCONNECTED)
#define eloop_cancel_timeout(...) ((void)0)
#define wpa_supplicant_notify_scanning(w,on) assert(!(on))
#define wpa_printf(...) ((void)0)
#define nw_supplicant_autoselect(w) assert(0)
#define nw_control_get_u32(e,key,v) (*(v) = (key)==NW_CONTROL_ATTR_OPERSTATE ? (e)->header.status : 5200, 0)
static int params_freed, reconnects;
#define wpa_scan_free_params(p) do { assert(p); free(p); params_freed++; } while(0)
"""
        src += lists + function(header, "struct wpa_radio {")[:-1] + ";\n"
        src += function(header, "struct wpa_radio_work {")[:-1] + ";\n"
        src += function(core, "static void radio_work_free(")
        src += function(core, "void radio_remove_works(")
        src += function(scan, "int wpas_abort_ongoing_scan(")
        src += function(core, "void wpas_request_disconnection(")
        src += between(scan, "static void wpas_trigger_scan_cb(", "\n\tif (wpa_s->mac_addr_rand_enable")
        src += "assert(0); }\n"
        src += "static int trigger(struct wpa_supplicant *wpa_s) {\n"
        src += between(function(scan, "int wpa_supplicant_trigger_scan("),
                       "\tif (wpa_s->scan_work)", "\tif (default_ies)")
        src += "return 0; }\n"
        src += function(frontend, "static struct wpa_ssid *only_enabled_profile(")
        src += r"""
static int fixed_command(struct wpa_supplicant *w, const char *cmd) {
  if (!strcmp(cmd,"DISCONNECT")) wpas_request_disconnection(w);
  else { assert(!strcmp(cmd,"RECONNECT")); reconnects++; w->disconnected=0; }
  return 0;
}
static int nw_supplicant_request(struct wpa_supplicant *supplicant, const struct nw_control_view *event) {
  int result=-1;
  switch(event->header.operation) {
"""
        src += between(frontend, "  case NW_CONTROL_DISCONNECT_REQUEST:", "  case NW_CONTROL_SCAN_REQUEST:")
        src += between(frontend, "  case NW_CONTROL_POWER_REQUEST:", "  default:")
        src += "} assert(!result); return result; }\n"
        src += between(adapter, "static void sheng_event(", "  if (operation == NW_CONTROL_ASSOC_RESULT")
        src += r"""
  assert(0); /* An old completion must not reach the current scan. */
}
static void emit(struct sheng_driver *d, unsigned op, unsigned power, uint64_t gen) {
  struct nw_control_view e={{op,power,gen}}; sheng_event(d,&e);
}
static void add_scan(struct wpa_supplicant *w, int active) {
  struct wpa_radio_work *item=calloc(1,sizeof(*item));
  item->wpa_s=w; item->type="scan"; item->started=active; item->cb=wpas_trigger_scan_cb;
  dl_list_add_tail(&w->radio->work,&item->list);
  if (active) { w->scan_work=item; w->radio->num_active_works++; }
  else item->ctx=malloc(1);
}
int main(void) {
  struct wpa_radio r={0}; dl_list_init(&r.work);
  struct wpa_ssid profile={0}; struct wpa_config conf={.ssid=&profile};
  struct wpa_supplicant w={.radio=&r,.conf=&conf,.last_ssid=&profile,.wpa_state=WPA_COMPLETED};
  struct wpa_supplicant peer={.radio=&r};
  struct sheng_driver d={.context=&w,.generation=1};
  add_scan(&w,1); add_scan(&w,0); add_scan(&peer,0);
  w.own_scan_running=1; w.scan_res_handler=&w;
  emit(&d,NW_CONTROL_POWER_REQUEST,1,1);
  assert(w.wpa_state==WPA_COMPLETED && w.scan_work && !seen);
  emit(&d,NW_CONTROL_DISCONNECT_REQUEST,0,1);
  assert(trigger(&w)==-1 && dl_list_len(&r.work)==3 && !seen);
  emit(&d,NW_CONTROL_POWER_REQUEST,0,2);
  emit(&d,NW_CONTROL_POWER_REQUEST,0,2);
  emit(&d,NW_CONTROL_POWER_REQUEST,1,3);
  assert(reconnects==1 && trigger(&w)==0);
  assert(!w.own_scan_running && !w.scan_res_handler && !r.num_active_works);
  assert(dl_list_len(&r.work)==1 && params_freed==1 && seen==1);
  add_scan(&w,1); w.own_scan_requested=1;
  emit(&d,NW_CONTROL_SCAN_DONE,0,1);
  emit(&d,NW_CONTROL_POWER_REQUEST,0,2);
  assert(w.scan_work && w.own_scan_requested && r.num_active_works==1 && seen==1);
  emit(&d,NW_CONTROL_POWER_REQUEST,0,4);
  assert(!w.scan_work && !w.own_scan_requested && !r.num_active_works && seen==2);
  radio_remove_works(&peer,"scan",0);
  assert(dl_list_empty(&r.work) && params_freed==2);
}
"""
        self.run_host(src)

    def test_selection(self):
        ev, = original_sources("wpa_supplicant/events.c")
        adapter = (WIFI / "userspace/driver_sheng.c").read_text()
        prepare = (WIFI / "tools/prepare-supplicant.py").read_text()
        staged = {"wpa_supplicant/events.c": ev.encode()}
        scope = dict(staged=staged, changes={}, hashlib=hashlib)
        exec(between(prepare, "def replace(", 'replace("src/drivers/drivers.mak"'), scope)
        exec(between(prepare, "select_scan = ", "for name, data in staged.items():"), scope)
        ev = staged["wpa_supplicant/events.c"].decode()
        src = PREAMBLE + between(adapter, "struct sheng_survey {", "static void sheng_drain(")
        src += function(adapter, "static int sheng_scan(")
        frontend = (WIFI / "userspace/nw_supplicant_frontend.c").read_text()
        src += between(frontend, "static struct wpa_ssid *only_enabled_profile(",
                       "static int has_enabled_network(")
        for name in ("struct wpa_bss *\nwpa_supplicant_select_bss(",
                     "struct wpa_bss * wpa_supplicant_pick_network(",
                     "int wpa_supplicant_need_to_roam_within_ess(",
                     "static int wpa_supplicant_need_to_roam(",
                     "int wpa_supplicant_connect("):
            src += function(ev, name)
        src += "static int select_peer(struct wpa_supplicant *wpa_s) {\n"
        src += "struct wpa_bss *selected; struct wpa_ssid *ssid=NULL; int new_scan=1;\n"
        src += between(ev, "#ifdef CONFIG_DRIVER_SHENG\n\tint prefer_5ghz = ",
                       "} else {\n\t\twpa_s->no_suitable_network++")
        src += "} return -1; }\n"
        src += "static int process(struct wpa_supplicant *wpa_s, union wpa_event_data *data, int own_request){\n"
        src += between(ev, "\twpas_notify_scan_results(wpa_s);\n\n\twpas_notify_scan_done", "\n\tif (ap) {")
        src += "if (data->scan_info.aborted) return 0;\n"
        src += between(ev, "#ifdef CONFIG_DRIVER_SHENG\n\tif (own_request", "\treturn wpas_select_network_from_last_scan(")
        src += "return select_peer(wpa_s); }\n"
        event = between(adapter, "static void sheng_event(", "  case NW_CONTROL_AUTH_FRAME:") + "} }\n"
        src += RUN.replace("@EVENT@", event)
        self.run_host(src)

    def run_host(self, src):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "roam.c"
            binary = path.with_suffix(".exe" if os.name == "nt" else "")
            path.write_text(src)
            subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=c11",
                            str(path), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
