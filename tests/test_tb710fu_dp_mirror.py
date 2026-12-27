"""Offline contracts and host replay for TB710FU DP mirror."""
import ast
import os
import re
import runpy
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def ordered(test, code, *needles):
    i = 0
    for needle in needles:
        found = code.find(needle, i)
        test.assertNotEqual(found, -1, needle)
        i = found + len(needle)


class MirrorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dp = read("package/Tb710fuOtg/Tb710fuDpScanout.h")
        cls.gop = read("package/GopDisplayMirror.h")
        cls.gen = read("scripts/build-tb710fu-gop-display.py")

    def test_generated_frame_lifetime(self):
        checks = runpy.run_path(str(ROOT / "scripts/check-gop-display-layout.py"))
        if not checks["UPSTREAM"].is_file():
            self.skipTest("pinned GopFramebuffer checkout unavailable")
        code = checks["load_generator"]().transform_display(checks["UPSTREAM"])
        ordered(self, code, "#include <IOKit/IOMemoryDescriptor.h>",
                'extern "C" void tb710fu_gop_mirror_frame(')
        ordered(self, code, "void latchTick()", "tbDirectLatchReady()", "if(pending)",
                "shownSlot=pendingSlot", "request=latchRequest", "retireSwap(request,true,latchNow)")
        ordered(self, code, "bool retireSwap(", "if(!activateOnlyPendingSwap(request))return false;",
                "mirrorSurface==directSlots[shownSlot].surface", "kRequestRect0",
                "tb710fu_gop_mirror_frame(shown.surface,shown.memory,nullptr,",
                "native_legacy_surface_base_offset(shown.surface),shownStride,rect,tbSlotUncached[shownSlot],pages,tbMirrorComp)",
                "else if(directBoot)", "nullptr,nullptr,bootMapping,0,tbDirectBootStride",
                "scanReturnRetired(request)", "native_legacy_parent_complete_current_swap(this)")
        ordered(self, code, "void noteScanTaken(", "tb710fu_gop_mirror_reuse(",
                "noteScanTaken(next,directSlots[slot].memory)")
        ordered(self, code, "noteScanTaken(request,scanBlankPtr())", "native_legacy_fill_pixels(",
                "finishTransfer(request,false,mach_absolute_time())")
        self.assertIn("if(primary)tb710fu_gop_mirror_panel(nullptr,false)", code)
        ordered(self, code, "tbMirrorComp[0]=tbMirrorComp[1]=tbMirrorComp[2]=0", "tb710fu_dpu_ubwc_get_slot(",
                "&tbMirrorComp[0],&tbMirrorComp[1],&tbMirrorComp[2]",
                "if(useUbwc)", "tbUbwcActive=true")
        self.assertIn("tbDirectFlushMask==0x40007u", code)
        ordered(self, code, "void tbProbeDirectPipes()", "s.off==0x28000u && a0>=0xd6c00000u",
                "a0<0xd7c00000u)continue;", "if(a0>=bootBase", "if(c==2u && intf==1u)continue;",
                "tbDirectCtlFlush[tbDirectCtlCount++]", "tbProbeDirectPipes();", "tb710fu_gop_mirror_panel(bootMapping")

    def test_pre_migration_firmware_reservation(self):
        # 5c9dcede moved UEFI to unixnu-tb710uefi. Check its parent's board
        # map locally, without claiming to verify the separate firmware tree.
        source = ("ffe9115f308d3c198429c5d108e83c18f1715ba4:"
                  "firmware/overlay/Platforms/Lenovo/tb710fuPkg/Library/MemoryMapLib/MemoryMapLib.c")
        result = subprocess.run(
            ["git", "cat-file", "blob", source], cwd=ROOT, capture_output=True,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
        self.assertEqual(result.returncode, 0, f"Missing offline UEFI source {source}: {result.stderr!r}")
        self.assertRegex(result.stdout.decode("utf-8"),
                         r'"Display_Reserved",\s+0xD5100000, 0x02B00000, AddMem, MEM_RES,')

    def test_reserved_domain_and_source_bounds(self):
        for file in ("patches/ufs/0012-tb710fu-dpu-scanout.patch",
                     "package/Tb710fuSourceStorage/Tb710fuDpuTables.inc"):
            self.assertIn("phys >= splash && phys < splashEnd", read(file))
        self.assertIn("pa >= 0xd5100000 && pa < 0xd7c00000",
                      read("patches/xnu/gpu-abi/0002-tb710fu-scanout-writecombine.patch"))
        self.assertIn("kBase = kEnd - 2u * kSlotBytes", self.gop)
        self.assertLess(0xd5100000 + 3200 * 2000 * 4 + 16384, 0xd6c00000)
        self.assertLessEqual(1920 * 1080 * 4, (0xd7c00000 - 0xd6c00000) // 2)
        for term in ("kIOMapReadOnly", "right > f.stride / 4u", "f.offset > view->getLength()",
                     "bottom > (view->getLength() - f.offset) / f.stride"):
            self.assertIn(term, self.gop)
        for term in ("PE_current_console", "v_baseAddr", "direct_snapshot", "fbPhys", "native_ufs_dpu_map"):
            self.assertNotIn(term, self.dp + self.gop)
        ordered(self, self.gop, "tb710fu_gop_mirror_prepare(", "bzero(", "dsb sy", "return ok ? kBase : 0")

    def test_letterbox_and_source_sampling(self):
        for width, height, expected in ((1920, 1080, (1728, 1080, 96, 0)),
                                        (1280, 720, (1152, 720, 64, 0)),
                                        (640, 480, (640, 400, 0, 40))):
            w, h = width, width * 2000 // 3200
            if h > height:
                h, w = height, height * 3200 // 2000
            self.assertEqual((w, h, (width-w)//2, (height-h)//2), expected)
            for origin, extent, out in ((0, 3200, w), (37, 2048, w), (15, 1700, h)):
                indices = [origin + (2*i+1)*extent//(2*out) for i in range(out)]
                self.assertTrue(origin <= indices[0] <= indices[-1] < origin + extent)
                self.assertLessEqual(origin + extent - indices[-1], (extent+out-1)//out)
        self.assertIn("g.columns[x]", self.gop)
        self.assertIn("(y + top) * g.width + left", self.gop)

    def test_external_registers_and_latch(self):
        for term in ("kDmaFlush = 1u << 24", "kMux = 0x25cu", "kFetch = 0x0fcu",
                     "wr(kCtl2 + 0x078u, 2u)", "wr(kCtl2 + 0x014u, 0xf0000000u)",
                     "first = y * ht + x", "(y + vActive) * ht - hFront - 1u"):
            self.assertIn(term, self.dp)
        self.assertEqual(set(re.findall(r"\bwr\((\w+)", self.dp)), {"kDma2", "kLm2", "kIntf0", "kCtl2", "uint32_t"})
        ordered(self, self.dp, "static bool start(", "if (!available())", "tb710fu_gop_mirror_prepare(",
                "if (!iova)", "wr(kDma2 + kDmaAddress, iova)", "wr(kIntf0, 1u)",
                "if (present(0))", "tb710fu_gop_mirror_sink(present)", "stop();")
        ordered(self, self.dp, "static bool present(", "rd(kCtl2 + kCtlFlush) & kDmaFlush",
                "frameCount() == gScanout.submittedAt", "if (!iova) return true;",
                "wr(kDma2 + kDmaAddress, iova)", "wr(kCtl2 + kCtlFlush, kDmaFlush)")
        ordered(self, self.dp, "static void stop()", "tb710fu_gop_mirror_sink(nullptr)", "wr(kIntf0, 0u)")

    def test_async_handoff_and_sleep(self):
        ordered(self, self.gop, "static void run(", "frame.retain()", "IOLockUnlock(g.frames)",
                "sink(0)", "draw(frame, epoch)", "dsb sy", "IOLockLock(g.frames)",
                "epoch == g.epoch", "sink(kBase + g.back * kSlotBytes)", "g.back ^= 1u", "frame.release()")
        self.assertIn("if (!frame.memory && !frame.copy) { ++g.epoch; g.used = 0; }", self.gop)
        self.assertIn("if (page ? g.reading == page : g.readingCopy) ++g.epoch", self.gop)
        self.assertIn("becameReady && !tb710fu_backlight_is_off()", self.gop)
        ordered(self, self.gop, "tb710fu_gop_mirror_power(int on)", "if (!on) GopMirror::publish({})",
                "tb710fu_dp_display_power(on)")
        ordered(self, read("package/Tb710fuInput/Tb710fuBacklightPm.cpp"),
                "const bool ok = (gBlLastResult == 0);", "IOLockUnlock(lock);",
                "tb710fu_gop_mirror_power(!tb710fu_backlight_is_off())")
        self.assertIn("tb710fu_dp_display_power(int on)", read("package/Tb710fuOtg/Tb710fuOtg.cpp"))

    def test_linear_write_generation(self):
        checks = runpy.run_path(str(ROOT / "scripts/check-gop-display-layout.py"))
        if not checks["UPSTREAM"].is_file():
            self.skipTest("pinned GopFramebuffer checkout unavailable")
        code = checks["load_generator"]().transform_display(checks["UPSTREAM"])
        start = code.index('extern "C" bool tb710fu_gop_mirror_fence(')
        fence = code[start:code.index("\n}", start)+2]
        header = self.gop
        state = header[header.index('extern "C" {\nunsigned tb710fu_gop_mirror_session'):header.index('static IOMemoryMap *sourceView')]
        gpu = ast.parse(read("scripts/build-tb710fu-a750.py"))
        hook, = (n.value for n in ast.walk(gpu) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                 and 'recordSurfaceWrites(job->writes,' in n.value and 'tb710fu_gop_mirror_submit(' in n.value)
        user_source = ROOT / ".work/t16-adreno-0bd6c5e/NativeAdrenoUserClient.cpp"
        if not user_source.is_file():
            self.skipTest("pinned Adreno740 UserClient source unavailable")
        make_view = runpy.run_path(str(ROOT / "scripts/build-tb710fu-a750.py"))["make_compile_view"]
        view, = (n.value for n in ast.walk(gpu) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "gen_user_client" for t in n.targets))
        with tempfile.TemporaryDirectory() as tmp:
            user = make_view(Path(tmp), user_source, ast.literal_eval(view.args[2]),
                             ast.literal_eval(view.args[3])).read_text()
        ordered(self, user, "NativeAdrenoUserClient::freeBo(", "if(unmap)",
                "tb710fu_dpu_unpair_ubwc_companion(entry->memory.spans()[0].physical)",
                "NativeAdrenoUserClient::setMetadata(", '"DPMR"', "tb710fu_gop_mirror_confirm(",
                "const int rc=tb710fu_dpu_pair_ubwc_companion(", "tb710fu_gop_mirror_bind_import(",
                "IOFree(pages,", "if(rc!=0)", 'memcpy(comp->metadata,"UBWC",4)')
        method = user[user.index('IOReturn NativeAdrenoUserClient::setMetadata('):
                      user.index('IOReturn NativeAdrenoUserClient::getMetadata(')]
        release = user[user.index('    if(entry->imported && entry->metadata_bytes==20u', user.index('::freeBo(')):
                       user.index('    const size_t bytes=entry->memory.bytes();')]
        scaled = checks["scaled_replay"]()
        edges = scaled[scaled.index("static void *IOMalloc("):scaled.index("namespace GopMirror {")]
        registry = scaled[scaled.index("constexpr unsigned kUbwcSlots"):scaled.index("struct Write { uint64_t first_pa")]
        support = read("package/GopDisplaySupport.cpp")
        binding = support[support.index('static bool mirrorRegistered('):
                          support.index('extern "C" bool native_adreno_note_ubwc_companion(')]
        worker = header[header.index('static void run('):header.index('extern "C" void tb710fu_gop_mirror_panel')]
        reuse = header[header.index('extern "C" void tb710fu_gop_mirror_reuse('):
                       header.index('extern "C" void tb710fu_gop_mirror_power(')]
        attach = header[header.index('extern "C" void tb710fu_gop_mirror_sink('):]
        ordered(self, read("package/GopDisplaySupport.cpp"), "SYSCTL_PROC(_hw, OID_AUTO, tb710fu_dp_mirror_dpmr,",
                "CTLTYPE_INT | CTLFLAG_RD | CTLFLAG_LOCKED", 'GopMirror::sessionSysctl, "IU"')
        cpp = r"""
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
extern "C" void tb710fu_dpu_ubwc_note_gpu_write(uint64_t,uint32_t,uint32_t);
struct NativeAdrenoSurfaceFenceInfo {
    uint32_t global_submitted,global_retired,ring_done[2],surf_target[2],recovery_epoch,detail_state,flags;
};
static NativeAdrenoSurfaceFenceInfo info;
static bool query(uint64_t a,uint64_t b,uint64_t c,NativeAdrenoSurfaceFenceInfo *out) {
    assert(a==11 && b==12 && c==13); *out=info; return true;
}
@FENCE@
@CLIENT_DECLS@
struct OSObject {
    void retain() {} void release() {} uint64_t getPhysicalAddress() { return 0; }
};
using IOMemoryDescriptor=OSObject;
using IOMemoryMap=OSObject;
using thread_call_t=void*;
using thread_call_param_t=void*;
static unsigned submits,draws,delayed,queued,change;
struct IOLock { bool held; };
static void IOLockLock(IOLock *l) { assert(!l->held); l->held=true; }
static void IOLockUnlock(IOLock *l) { assert(l->held); l->held=false; }
static bool tb710fu_backlight_is_off() { return false; }
static void thread_call_enter(void*) { ++queued; }
static void thread_call_enter_delayed(void*,uint64_t) { ++delayed; }
static void nanoseconds_to_absolutetime(uint64_t n,uint64_t *t) { *t=n; }
static uint64_t mach_absolute_time() { return 1; }
static bool present(uint32_t addr) { if(addr)++submits; return true; }
struct sysctl_oid {};
struct sysctl_req { int value; };
static int sysctl_handle_int(sysctl_oid*,int *v,int,sysctl_req *r) { r->value=*v; return 0; }
#define OSSafeReleaseNULL(p) ((p)=nullptr)
@STATE@
struct Key { uint64_t first_pa,mid_pa,last_pa,byte_len; };
struct Job { enum { JobWriteMax=16 }; Key writes[2]; unsigned write_count; bool writes_complete; };
static struct { bool partial; bool hasPartialAlias() {return partial;} } global_imports_;
static void recordSurfaceWrites(Key*,unsigned,bool) {}
static const void *vm_;
static unsigned queue=9;
static void submit(Job *job,unsigned value=23,unsigned index=1,unsigned mirrorSession=tb710fu_gop_mirror_session) {
    unsigned recovery_epoch_=5;
    @SUBMIT@
}
static Job both={{{11,12,13,12288},{21,22,23,12288}},2,true};
static Job linear={{{11,12,13,12288}},1,true};
static Job onlyComp={{{21,22,23,12288}},1,true};
static void draw(const Frame &frame,uint64_t) {
    ++draws;
    if(change==1)submit(&linear,24); // finished before the second query
    if(change==2)++info.recovery_epoch;
    if(change==3) { Frame other=frame; static OSObject b; other.memory=&b;
                    Job unrelated={{{30,31,32,12288}},1,true}; submit(&unrelated,25); publish(other); }
}
@WORKER@
@REUSE@
@ATTACH@
static unsigned failAlloc;
static bool failMap;
@EDGES@
@REGISTRY@
@BINDING@
using IOReturn=int;
enum { kIOReturnSuccess=0,kIOReturnBadArgument,kIOReturnNotReady,kIOReturnUnsupported,
       kIOReturnNotFound,kIOReturnNoResources,kIOReturnNoMemory,kIOReturnBusy,NativeAdrenoAbiMetadataBytes=64 };
struct NativeAdrenoAbiMetadata { uint64_t handle; unsigned bytes,reserved; char text[64]; };
using NativeAdrenoWriteTarget=GopMirror::Key;
struct Span { uint64_t physical,bytes; };
struct Memory {
    void *desc;
    unsigned count;
    Span list[4];
    bool ro=false;
    bool readOnly() const {return ro;}
    bool imported() const {return desc!=nullptr;}
    void *importedDescriptor() const {return desc;}
    size_t bytes() const {return count*4096;}
    unsigned spanCount() const {return count;}
    const Span *spans() const {return list;}
};
struct Entry {
    Memory memory;
    uint64_t mapped;
    bool imported=true,unreleasable=false,mapped_state=true;
    unsigned metadata_bytes=0;
    char metadata[64]={};
};
struct VM {
    unsigned permissions=3;
    bool valid=true;
    int describe(uint64_t,uint64_t*,size_t*,unsigned *p){*p=permissions;return 0;}
    bool describeSurfaceTarget(uint64_t h,NativeAdrenoWriteTarget *out){
        *out=GopMirror::both.writes[h-1];return valid;
    }
};
struct Submit { unsigned epoch=5; unsigned recoveryEpoch(){return epoch;} };
struct NativeAdrenoUserClient {
    Entry entries[2];
    VM *vm_;
    Submit *submit_;
    bool open_=true;
    unsigned queue_base_=8,queue_capacity_=8;
    Entry *find(uint64_t h) {return h==1 || h==2 ? &entries[h-1] : nullptr;}
    IOReturn setMetadata(const NativeAdrenoAbiMetadata *);
    void releaseComp() {
        Entry *entry=&entries[1];
        @RELEASE@
    }
    int pair(){
        NativeAdrenoAbiMetadata req={1,28,0,"UBWC"};
        uint64_t h=2;uint32_t meta[]={4096,12800,128,12288};
        memcpy(req.text+4,&h,8);memcpy(req.text+12,meta,sizeof(meta));return setMetadata(&req);
    }
    int confirm(uint32_t fence=23,uint64_t comp=2,unsigned bytes=20,unsigned reserved=0,
                unsigned session=tb710fu_gop_mirror_session){
        NativeAdrenoAbiMetadata req={1,bytes,reserved,"DPMR"};
        memcpy(req.text+4,&comp,8);memcpy(req.text+12,&fence,4);
        memcpy(req.text+16,&session,4);return setMetadata(&req);
    }
};
@METHOD@
int main() {
    using namespace GopMirror;
    IOLock f={},w={}; g.frames=&f; g.writer=&w; g.panel=true;
    OSObject a,b;
    Frame frame={&a,&a,nullptr,0,12800,0,0,3200,2000,true,{11,12,13,12288},{21,22,23},UINT64_MAX,{}};
    VM vm,foreign; Submit gpu;
    GopMirror::vm_=&vm;
    NativeAdrenoUserClient client={{{{&a,3,{{11,4096},{12,4096},{13,4096}}},1},
                                    {{&b,3,{{21,4096},{22,4096},{23,4096},{24,4096}}},2}},&vm,&gpu};
    auto &anchor=client.entries[0]; auto &comp=client.entries[1];
    memcpy(anchor.metadata,"keep",4); anchor.metadata_bytes=4;
    tb710fu_dpu_ubwc_note_slot(0,11,true);
    failMap=true; assert(client.pair()==kIOReturnNoResources);
    assert(!g.bindings[0].descriptor && !gUbwcSlots[0].paired && gUbwcReg[0].valid);
    failMap=false; client.releaseComp(); tb710fu_dpu_ubwc_note_slot(0,0,false);
    failAlloc=2; assert(client.pair()==kIOReturnNoResources);
    assert(!g.bindings[0].descriptor); // page copy failed, with no slot or registry entry
    assert(client.pair()==kIOReturnNoResources); // registered, slot not created yet
    assert(g.bindings[0].descriptor==&b && gUbwcReg[0].valid && !gUbwcSlots[0].valid);
    tb710fu_dpu_ubwc_note_slot(0,11,true);
    assert(gUbwcSlots[0].paired && client.pair()==0);
    assert(comp.metadata_bytes==4 && !memcmp(comp.metadata,"UBWC",4));
    sysctl_req r={};
    sessionSysctl(nullptr,nullptr,0,&r); assert(!r.value);
    publish(frame); tb710fu_gop_mirror_sink(present);
    sessionSysctl(nullptr,nullptr,0,&r); assert(r.value==1);
    auto tick=[](){run(nullptr,nullptr);};
    info={25,25,{25,23},{0,0},5,2,0}; // completed jobs disappear from surf_target
    tick(); assert(!queued && !submits && !draws); // queued work from an old attachment
    submit(&linear,17); submit(&onlyComp); publish(frame); tick(); assert(!submits && !draws && client.confirm());
    Frame inFlight=frame; inFlight.flipSerial=tb710fu_gop_mirror_published;
    submit(&both); publish(inFlight); tick(); assert(!submits && !draws); // write between flip and latch
    publish(frame); tick(); assert(!submits && !draws); // same write set, no A2D acknowledgement
    assert(client.confirm(0) && client.confirm(22) && client.confirm(23,1) && client.confirm(23,3));
    assert(client.confirm(23,2,16) && client.confirm(23,2,20,1) && client.confirm(23,2,20,0,0));
    comp.mapped_state=false; assert(client.confirm()); comp.mapped_state=true;
    comp.memory.ro=true; assert(client.confirm()); comp.memory.ro=false;
    vm.permissions=1; assert(client.confirm()); vm.permissions=3;
    vm.valid=false; assert(client.confirm()); vm.valid=true;
    gpu.epoch=6; assert(client.confirm()); gpu.epoch=5;
    client.vm_=&foreign; assert(client.confirm()); client.vm_=&vm;
    client.queue_base_=16; assert(client.confirm()); client.queue_base_=8;
    NativeAdrenoUserClient other=client; assert(other.confirm());
    const unsigned wasQueued=queued;
    assert(!client.confirm() && queued==wasQueued+1); // late, still current
    assert(!client.confirm() && queued==wasQueued+1); // duplicate does not wake
    assert(!client.pair()); // repeat registration keeps its confirmation
    assert(anchor.metadata_bytes==4 && !memcmp(anchor.metadata,"keep",4));
    assert(comp.metadata_bytes==4 && !memcmp(comp.metadata,"UBWC",4));
    tick(); assert(submits==1 && draws==1);
    info.ring_done[1]=22; tick(); assert(delayed==1 && draws==1);
    info.ring_done[1]=23; info.surf_target[0]=26; tick(); assert(delayed==2 && draws==1);
    info.surf_target[0]=0; tick(); assert(submits==2);
    info.flags=1; tick(); assert(submits==2); // globally retired, no per-page proof
    info.flags=0; change=1; tick(); assert(submits==2 && draws==3);
    assert(client.confirm()); // linear page overwritten in a later submit
    submit(&both); assert(!client.confirm()); publish(frame); change=2; tick(); assert(submits==2 && draws==4);
    info.recovery_epoch=5; change=3; tick(); assert(submits==3); // unrelated swap
    change=0; global_imports_.partial=true; submit(&both); publish(frame); tick(); assert(submits==3);
    global_imports_.partial=false; both.writes_complete=false; submit(&both); publish(frame); tick(); assert(submits==3);
    comp.memory.count=4; assert(!client.pair()); // whole 16K import for a 12K layout
    frame.companion[1]=23;frame.companion[2]=24;
    both.writes_complete=true; both.writes[1]={21,22,24,16384}; submit(&both); assert(client.confirm()); publish(frame); tick(); assert(submits==3);
    both.writes[1]={21,23,24,16384}; submit(&both,0xfffffffeu,0); assert(!client.confirm(0xfffffffeu)); publish(frame); tick(); assert(submits==4);
    OSObject replacement;
    comp.memory.desc=&replacement; assert(!client.pair()); publish(frame); tick(); assert(submits==4);
    submit(&both); client.releaseComp(); publish(frame); tick(); assert(submits==4 && client.confirm());
    comp.memory.desc=nullptr;comp.imported=false;assert(!client.pair());
    assert(g.bindings[0].descriptor==&comp.memory); submit(&both); assert(client.confirm());
    client.releaseComp(); assert(!g.bindings[0].descriptor);
    comp.memory.desc=&b;comp.imported=true;assert(!client.pair());
    submit(&both,26); publish(frame);
    Frame newer=frame; newer.pages[0]=99; newer.companion[0]=0;
    publish(newer); const auto superseded=queued;
    (void)client.confirm(26); assert(queued==superseded && g.latest.pages[0]==99);
    submit(&both,27); publish(frame); publish({}); assert(client.confirm(27));
    submit(&both); publish(frame); tb710fu_gop_mirror_reuse(&a); assert(client.confirm());
    submit(&both); publish(frame);
    const auto oldSession=tb710fu_gop_mirror_session;
    tb710fu_gop_mirror_sink(nullptr);
    sessionSysctl(nullptr,nullptr,0,&r); assert(!r.value);
    tb710fu_gop_mirror_sink(present); tick(); assert(submits==4);
    submit(&both,23,1,oldSession); publish(frame); tick(); assert(submits==4 && client.confirm());
    submit(&both); publish(frame); assert(client.confirm(23,2,20,0,oldSession)); tick(); assert(submits==4);
    frame.companion[0]=0;
    publish(frame); tick(); assert(submits==5);
    change=1; tick(); assert(submits==5); // linear source reused during draw
    tb710fu_gop_mirror_reuse(&a); tick(); assert(submits==5); // delayed retry after cancellation
    frame.memory=nullptr; frame.copy=&a; publish(frame); tick(); assert(submits==6);
    tb710fu_gop_mirror_reuse(nullptr); tick(); assert(submits==6);
    tb710fu_gop_mirror_frame(nullptr,nullptr,nullptr,0,0,nullptr,false,nullptr,nullptr);
    tick(); assert(submits==7); // explicit blank remains valid
}
"""
        cpp = cpp.replace("@FENCE@", fence.replace("!&native_adreno_surface_fence ||", "")
                          .replace("native_adreno_surface_fence(", "query("))
        cpp = cpp.replace("@STATE@", state).replace("@WORKER@", worker).replace("@ATTACH@", attach).replace("@SUBMIT@", hook)
        edges = edges.replace("return malloc(n);", "return failAlloc && !--failAlloc ? nullptr : malloc(n);")
        cpp = cpp.replace("@EDGES@", edges.replace("if (aliasDuringMap)", "if (failMap) return 0; if (aliasDuringMap)"))
        cpp = cpp.replace("@REGISTRY@", registry).replace("@BINDING@", binding)
        cpp = cpp.replace("@METHOD@", method).replace("@RELEASE@", release)
        cpp = cpp.replace("@CLIENT_DECLS@", ast.literal_eval(view.args[3]))
        cpp = cpp.replace("@REUSE@", reuse).replace('__asm__ volatile("dsb sy" ::: "memory");', '')
        if os.environ.get("CXX"):
            compiler = shlex.split(os.environ["CXX"])
        elif shutil.which("c++"):
            compiler = ["c++"]
        elif shutil.which("zig"):
            compiler = ["zig", "cc"]
        else:
            self.skipTest("host C++ compiler unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "mirror.cpp"
            src.write_text(cpp, encoding="utf-8")
            exe = src.with_suffix(".exe")
            subprocess.run([*compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_refresh_domains(self):
        # A 10 ms copy spans a normal 144 Hz swap. A later different source
        # must not cancel it. Reuse, blank or disconnect must cancel it.
        def simulate(events):
            epoch, reading, attached = 0, "A", True
            for event in events:
                if event in ("blank", "power-off", "detach") or event == "reuse-" + reading:
                    epoch += 1
                if event == "detach":
                    attached = False
            return attached and epoch == 0
        self.assertTrue(simulate(["B", "C"]))
        for event in ("reuse-A", "blank", "power-off", "detach"):
            self.assertFalse(simulate(["B", event, "C"]))


if __name__ == "__main__":
    unittest.main()
