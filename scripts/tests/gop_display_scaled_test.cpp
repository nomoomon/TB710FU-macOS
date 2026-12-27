// SPDX-License-Identifier: BSD-2-Clause-Patent
// check-gop-display-layout.py injects the actual slot registry and generated
// flip methods. Supply only the OS allocation, locking, mapping and MMIO edges.
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

using IOLock = int;
static void IOLockLock(IOLock *) {}
static void IOLockUnlock(IOLock *) {}
static void *IOMalloc(size_t n) { return malloc(n); }
static void IOFree(void *ptr, size_t) { free(ptr); }
using vm_offset_t = uintptr_t;
using addr64_t = uint64_t;
extern "C" bool native_legacy_pages_uncached(const uint64_t *, unsigned) { return true; }
static bool pmap_valid_address(uint64_t) { return false; }
static vm_offset_t phystokv(uint64_t) { abort(); }
static void clean_dcache64(addr64_t, unsigned, int) { abort(); }
static bool aliasDuringMap;
extern "C" void tb710fu_dpu_ubwc_note_slot(unsigned, uint64_t, bool);
static uint32_t native_ufs_dpu_map(unsigned slot, const uint64_t *, unsigned) {
    assert(slot >= 4 && slot < 8);
    if (aliasDuringMap) tb710fu_dpu_ubwc_note_slot(1,0x84000000u,false);
    return 0xc0000000u + (slot - 4u) * 0x2000000u;
}
namespace GopMirror { static void forget(const void *, uint64_t) {} }
static uint64_t tb710fu_gop_mirror_published;
static void tb710fu_gop_mirror_submit(unsigned,const unsigned long long (*)[4],unsigned,bool,unsigned,unsigned,unsigned,const void *,uint64_t) {
    abort(); // The panel-only replay must never submit mirror work.
}
static struct { bool hasPartialAlias() const { return false; } } global_imports_;
// @registry

struct Write { uint64_t first_pa,mid_pa=0,last_pa=0,byte_len=0; };
struct Job { enum { JobWriteMax=2 }; Write writes[2]; unsigned write_count; bool writes_complete; };
static uint64_t submittedPa;
static uint32_t submittedFence,submittedRing;
static void recordSurfaceWrites(const Write *writes,unsigned count,bool complete){
    assert(complete && count==2);submittedPa=writes[1].first_pa;
}
static void submit(uint64_t pa,uint32_t value,unsigned index){
    const unsigned mirrorSession=0,recovery_epoch_=0,queue=1;
    const void *vm_=nullptr;
    Job data={{{0x70100000u},{pa}},2,true};
    Job *job=&data;
    submittedFence=value;submittedRing=index;
    // @submit
}

static void tb710fu_dpu_ubwc_note_flip(bool, uint32_t) {}
static uint32_t tb710fu_dpu_ubwc_static_ctrl() { return 0x40000000u; }
struct Surface { unsigned w, h; };
static unsigned native_legacy_surface_width(Surface *s) { return s->w; }
static unsigned native_legacy_surface_height(Surface *s) { return s->h; }
static void getDisplayDimensions(uint32_t *w, uint32_t *h) { *w=3200; *h=2000; }
static void bind(unsigned pick, uint64_t firstPa, Surface *surface) {
    // @bind
}

static uint32_t registers[0x37000 / 4];
struct OriginalLegacySwapRequest {};
struct NativeAdrenoSurfaceFenceInfo {
    uint32_t global_submitted,global_retired,ring_done[2],detail_state,surf_target[2],recovery_epoch,flags;
};
struct Display {
    uint32_t *mdp = registers;
    uint32_t shownStride = 0;
    static constexpr unsigned kDirectSlots = 4;
    static constexpr uint32_t kBootIova = 0xb8000000, kBootStride = 12800;
    // @fields
    // @methods
    // @key
    struct DirectSlot { uint64_t physical,midPhysical,lastPhysical; } directSlots[4]={};
    OriginalLegacySwapRequest request={};
    const OriginalLegacySwapRequest *fenceFor=nullptr,*stagedRequest=nullptr,*latchRequest=nullptr;
    bool traceGpuComplete=false,tbFenceEarly=false,fenceCaptured=false,fenceSlow=false,e1HaveSurf=false;
    bool hasSurfaceFence=true,gopSurfaceFence=true,gopDirectPipeline=false;
    bool stagedReady=false,transferred=false,directBoot=false,shadowValid=false;
    void *surfaceFence=this,*globalFence=nullptr,*detailFence=nullptr;
    uint64_t tbFenceDeadline=0,fenceSince=0,e1StartUs=0,e1SurfReadyUs=0,stagedOffset=0,stagedBytes=0;
    uint64_t native_legacy_e1_stats[8]={},native_legacy_direct[3]={},native_legacy_pipe_stats[3]={};
    uint32_t fenceTarget=0,e1SurfTarget[2]={},e1SurfEpoch=0,e1Flags=0;
    uint32_t stagedStride=12800,stagedPlaneIova=0x80004000,stagedSx=13,stagedSy=37,stagedSw=2560,stagedSh=1963;
    int stagedSlot=0,pendingSlot=-1;
    unsigned queries=0,committed=0,completed=0;
    bool newPair=false;
    uint64_t queried=0;
    bool native_adreno_surface_fence(uint64_t first,uint64_t,uint64_t,NativeAdrenoSurfaceFenceInfo *s) {
        ++queries;queried=first;
        if(newPair && first!=directSlots[0].physical) {
            if(first==submittedPa) {
                s->surf_target[submittedRing]=submittedFence;
                s->ring_done[submittedRing]=completed;
                s->ring_done[1u-submittedRing]=32;
                // The default surface test must not use a different
                // ring's completion, even when the global test says done.
                s->global_submitted=s->global_retired=32;
            }
            return true;
        }
        s->surf_target[0]=first==directSlots[0].physical?4u:8u;
        s->ring_done[0]=completed;return true;
    }
    bool native_adreno_fences_detail(uint32_t *,uint32_t *,uint32_t *) { abort(); }
    bool native_adreno_fences(uint32_t *,uint32_t *) { abort(); }
    void disarmFenceWatch() {}
    uint64_t nowUs() { return 1; }
    int GpuTraceDisplayFence=0;
    int traceId(const OriginalLegacySwapRequest *) { return 0; }
    void gpuTraceEvent(...) {}
    // @fence
    const OriginalLegacySwapRequest *pendingSwapRequest() {return &request;}
    void untake(...) {abort();}
    void kickSwapQueue() {abort();}
    void clearStaged(){stagedRequest=nullptr;stagedReady=false;}
    void tbEnsureDirectCoherent(...) {}
    void native_legacy_swap_stage(...) {}
    void tbCommitPendingSwap(...) {++committed;}
    void native_legacy_blank_power(...) {}
    void countFormat(...) {}
    void stat(...) {}
    void note(...) {}
    void noteFlipDelay(...) {}
    void tbArmFirstLatch() {}
    void tryStageNext() {abort();}
    // @staged
};

static void firstWrite(Display d,bool evict,bool written) {
    const uint64_t pa=0x84000000u,comp=0x94000000u;
    const unsigned bytes=0x20000u+12800u*2000u,count=bytes/4096u;
    static uint64_t pages[count];
    for(unsigned i=0;i<count;++i)pages[i]=comp+i*4096ull;
    Surface native={3200,2000};
    bind(0,pa,&native);
    d.directSlots[0].physical=pa;d.newPair=true;d.completed=4;
    if(!evict) {
        d.stagedRequest=d.latchRequest=&d.request;
        d.advanceStagedFence();
        assert(d.stagedReady && d.queried==pa && !d.committed);
    }
    assert(tb710fu_dpu_pair_ubwc_companion(pa,pages,count,0x20000,12800,256,bytes)==0);
    auto &r=gUbwcReg[0];auto &s=gUbwcSlots[0];
    assert(s.paired && !s.gpuWritten && !r.gpuWritten && !s.firstWriteFence);
    assert(Display::tbCompanionKey(0).first==comp);
    assert(!tb710fu_dpu_ubwc_get_slot(0,nullptr,nullptr,nullptr,nullptr,nullptr,nullptr,nullptr));
    // Evict only a non-staged slot. The producer can still target the
    // promoted texture while only the registry's saved mapping remains.
    if(evict)tb710fu_dpu_ubwc_note_slot(0,0,false);
    submit(written?comp:comp+0x2000000,8,evict?1:0);
    if(evict && written)assert(!s.valid && r.valid && r.firstWriteFence==8 && r.firstWriteRing==1);
    assert(!s.gpuWritten && !r.gpuWritten && r.firstWriteFence==(written?8u:0u));
    if(written)assert(gUbwcUnwrittenMask==(evict?0u:1u));
    else assert((gUbwcUnwrittenMask&(1u<<kUbwcSlots))!=0);
    if(evict) {
        bind(0,pa,&native);
        d.stagedRequest=&d.request;
    }
    assert(s.firstWriteFence==r.firstWriteFence && s.firstWriteRing==r.firstWriteRing);
    d.latchRequest=nullptr;d.completed=7;
    if(evict)d.advanceStagedFence();else d.flipStagedNow();
    if(written) {
        assert(d.queried==comp && !d.committed && !d.stagedReady && d.stagedRequest);
        assert(!s.gpuWritten && !r.gpuWritten && (gUbwcUnwrittenMask&1u));
        assert(d.e1SurfTarget[evict?1:0]==8 && d.fenceTarget==32);
        d.completed=8;d.advanceStagedFence();
        assert(s.gpuWritten && r.gpuWritten && !(gUbwcUnwrittenMask&1u));
        assert(d.committed==1 && d.tbUbwcActive && d.tbScaledActive);
        assert(registers[0x4014/4]==0xc0020000 && registers[0x401c/4]==0xc0000000);
    } else {
        assert(!s.gpuWritten && !r.gpuWritten && !d.tbUbwcActive);
        assert(d.committed==1 && d.tbScaledActive && registers[0x4014/4]==0x80004000);
    }
    tb710fu_dpu_unpair_ubwc_companion(comp);
    tb710fu_dpu_ubwc_note_slot(0,0,false);
    assert(!s.valid && !r.valid && !gUbwcUnwrittenMask);
    memset(registers,0,sizeof(registers));
}

static void shadowCleanup() {
    const uint64_t pa=0x84000000u;
    Surface native={3200,2000},small={1280,800};
    uint64_t page=0x94000000u;
    auto pair=[&](uint64_t addr){
        bind(0,addr,&native);
        assert(tb710fu_dpu_pair_ubwc_companion(addr,&page,1,512,256,64,4096)==0);
    };
    pair(pa);
    submit(page,8,1);
    pair(pa);
    assert(gUbwcReg[0].firstWriteFence==8 && gUbwcUnwrittenMask==1);
    // Same linear address, different backing. Don't inherit the old write.
    page+=4096;pair(pa);
    assert(!gUbwcReg[0].firstWriteFence && !gUbwcSlots[0].firstWriteFence);
    assert(gUbwcUnwrittenMask==(1u|(1u<<kUbwcSlots)));
    submit(page-4096,10,0);
    assert(!gUbwcReg[0].firstWriteFence && !gUbwcSlots[0].gpuWritten);
    bind(0,pa,&small);
    assert(!gUbwcReg[0].valid && !gUbwcUnwrittenMask);
    pair(pa);
    gUbwcSlots[0].compDesc=gUbwcReg[0].compDesc=&native;
    native_adreno_clear_ubwc_by_companion(&native);
    assert(!gUbwcReg[0].valid && !gUbwcSlots[0].paired && !gUbwcUnwrittenMask);
    // Fill every shadow and evict its oldest entry. No stale bit may be
    // inherited by the replacement or survive the last unpair.
    const uint64_t first=page;
    for(unsigned i=0;i<=kUbwcRegMax;++i) {
        page=first+4096ull*i;pair(pa+4096ull*i);
        tb710fu_dpu_ubwc_note_slot(0,0,false);
    }
    assert(gUbwcReg[0].compFirstPa==page);
    submit(first,9,1);
    assert(!gUbwcReg[0].firstWriteFence);
    for(unsigned i=1;i<=kUbwcRegMax;++i)tb710fu_dpu_unpair_ubwc_companion(first+4096ull*i);
    assert(!gUbwcUnwrittenMask);
    for(const auto &r:gUbwcReg)assert(!r.valid);
}

int main() {
    Display d;
    d.tbVigSavedCount = d.tbDirectPipeCount = 4;
    for (unsigned i=0; i<4; ++i) {
        const unsigned p=0x4000u+i*0x2000u;
        d.tbDirectPipes[i]={p+0x14u,p+0x24u,0,1u<<i};
        d.tbVigSaved[i]={p,(2000u<<16)|800u,i*800u,(2000u<<16)|800u,0,0,0,0,0,0,0};
    }
    firstWrite(d,false,true);
    firstWrite(d,false,false);
    firstWrite(d,true,false);
    firstWrite(d,true,true);
    shadowCleanup();
    puts("PASS fresh UBWC first-write submit, staged mark, registry-only write and unrelated write");
    puts("PASS ring isolation, same-address replacement, descriptor clear, 16 shadows, eviction, unpair");
    const uint64_t pa=0x84000000u;
    Surface native={3200,2000};
    bind(0,pa,&native);
    assert(tb710fu_dpu_has_direct_surface(pa));
    // A native surface's registered companion may survive direct-slot eviction.
    auto &r=gUbwcReg[0];
    r.valid=true; r.linearFirstPa=pa; r.compFirstPa=pa+0x10000000;
    // NativeMetal A740 BGRA8, 16x4 blocks. 200x500 flag bytes rounded to
    // 256x512. The pixel plane is at +128 KiB, even for an odd-origin crop.
    r.pixelPitch=12800; r.flagPitch=256; r.pixelOffset=0x20000;
    r.totalBytes=r.pixelOffset+2000u*r.pixelPitch; r.compPageCount=r.totalBytes/4096;
    r.compPages=(uint64_t *)malloc(r.compPageCount*sizeof(uint64_t));
    for(unsigned i=0;i<r.compPageCount;++i)r.compPages[i]=r.compFirstPa+4096ull*i;
    r.gpuWritten=true;
    tb710fu_dpu_ubwc_note_slot(0,0,false);
    bind(0,pa,&native);
    d.flip(0x80000000,12800,0,0,3200,2000,0);
    assert(d.tbUbwcActive && !d.tbScaledActive);
    assert(registers[0x4014/4]==0xc0020000 && registers[0x401c/4]==0xc0000000);
    assert(registers[0x4024/4]==12800 && registers[0x4028/4]==256);
    // Keep a completed linear fence behind a pending latch, then promote
    // before dequeue. The old target (4) cannot authorize the new one (8).
    d.directSlots[0].physical=pa;
    gUbwcSlots[0].paired=false;
    d.stagedRequest=d.latchRequest=&d.request;d.completed=4;
    d.advanceStagedFence();
    assert(d.stagedReady && d.queried==pa && !d.committed);
    gUbwcSlots[0].paired=true;d.latchRequest=nullptr;
    d.flipStagedNow();
    assert(!d.stagedReady && !d.committed && d.stagedRequest && d.queried==r.compFirstPa);
    d.completed=8;d.advanceStagedFence();
    assert(d.committed==1 && d.queries==3 && d.tbUbwcActive && d.tbScaledActive);
    // If the paired plane disappears while waiting, poll the linear target
    // of the same request instead of continuing to wait for its old fence.
    d.completed=4;d.stagedRequest=&d.request;
    d.advanceStagedFence();assert(!d.stagedReady && d.queried==r.compFirstPa);
    gUbwcSlots[0].paired=false;d.advanceStagedFence();
    assert(d.stagedReady && d.queried==pa && d.e1SurfTarget[0]==4);
    d.latchRequest=nullptr;d.flipStagedNow();
    assert(d.committed==2 && !d.tbUbwcActive && d.tbScaledActive);
    gUbwcSlots[0].paired=true;
    // Reuse this same, already-written native slot. Both immediate and
    // staged swaps pass the linear IOVA with its own base offset into flip.
    for(unsigned i=0;i<4;++i)d.tbVigSaved[i].opMode=0x40;
    const unsigned origins[]={0u,13u,640u};
    for(unsigned sx:origins) {
        const unsigned sy=37u, sw=2560u, sh=1963u;
        d.flip(0x80004000,12800,sx,sy,sw,sh,0);
        assert(d.tbUbwcActive && d.tbScaledActive);
        unsigned end=sx;
        for(unsigned k=0;k<4;++k) {
            const unsigned p=0x4000u+k*0x2000u;
            assert(registers[(p+0x14)/4]==0xc0020000 && registers[(p+0x1c)/4]==0xc0000000);
            assert(registers[(p+0x24)/4]==12800 && registers[(p+0x28)/4]==256);
            assert(registers[(p+0x38)/4]==0x80000041u);
            assert(registers[(p+0x30)/4]==(2u<<30) && registers[(p+0x44)/4]==0x40000000);
            const unsigned src=registers[p/4], pos=registers[(p+8)/4], x=pos&0xffff;
            assert((src>>16)==sh && (pos>>16)==sy && x>=sx && x<=end);
            if(!k)assert(x==sx);
            end=x+(src&0xffff); assert(end<=sx+sw);
        }
        assert(end==sx+sw);
    }
    d.flip(0x80004000,12800,0,0,3200,2000,0);
    assert(d.tbUbwcActive && !d.tbScaledActive && registers[0x4038/4]==0x41u);
    assert(registers[0x4008/4]==0 && registers[0x6008/4]==800);
    for(unsigned i=0;i<4;++i)d.tbVigSaved[i].opMode=0;
    Surface alias={1280,800};
    bind(1,pa,&alias);
    uint64_t first=0;
    assert(!tb710fu_dpu_has_direct_surface(pa));
    assert(!tb710fu_dpu_ubwc_get_slot_any(0,nullptr,nullptr,nullptr,nullptr,&first,nullptr,nullptr));
    assert(!tb710fu_dpu_ubwc_get_slot(0,nullptr,nullptr,nullptr,nullptr,&first,nullptr,nullptr));
    assert(!first);
    d.flip(0x80004000,12800,13,37,2560,1963,0);
    assert(!d.tbUbwcActive && d.tbScaledActive && registers[0x4014/4]==0x80004000);
    assert(registers[0x401c/4]==0 && registers[0x4028/4]==0 && registers[0x4038/4]==0x80000000u);
    tb710fu_dpu_ubwc_note_slot(1,0,false);
    assert(tb710fu_dpu_ubwc_get_slot_any(0,nullptr,nullptr,nullptr,nullptr,&first,nullptr,nullptr));
    assert(first==pa+0x10000000);
    assert(tb710fu_dpu_ubwc_get_slot(0,nullptr,nullptr,nullptr,nullptr,&first,nullptr,nullptr));
    // Reuse the same slot and physical anchor at 1x, then a different slot
    // for the 2x backing store. Every repaint must continue reading linear.
    Surface modes[]={{1280,800},{2560,1600}};
    for (auto &mode:modes) {
        for (unsigned slot=0; slot<3; ++slot) {
            const uint64_t anchor=pa+slot*0x2000000u;
            bind(slot,anchor,&mode);
            assert(!tb710fu_dpu_has_direct_surface(anchor));
            assert(!tb710fu_dpu_ubwc_get_slot_any(slot,nullptr,nullptr,nullptr,nullptr,nullptr,nullptr,nullptr));
        }
        for (unsigned frame=0; frame<9; ++frame) {
            const unsigned slot=frame%3, addr=0x80000000u+slot*0x2000000u;
            d.flip(addr,mode.w*4,0,0,mode.w,mode.h,slot);
            assert(!d.tbUbwcActive && d.tbScaledActive);
            unsigned end=0;
            for (unsigned i=0; i<4; ++i) {
                const unsigned p=0x4000u+i*0x2000u;
                assert(registers[(p+0x14)/4]==addr && registers[(p+0x24)/4]==mode.w*4);
                assert(!registers[(p+0x1c)/4] && !registers[(p+0x28)/4]);
                assert(registers[(p+0x38)/4]==(1u<<31));
                const unsigned src=registers[p/4], x=registers[(p+8)/4];
                assert((src>>16)==mode.h && x<=end);
                end=x+(src&0xffffu);
                assert(end<=mode.w);
                assert(registers[(p+0xa48)/4]==((2000u<<16)|800u));
            }
            assert(end==mode.w);
        }
    }
    bind(0,pa,&native);
    assert(tb710fu_dpu_has_direct_surface(pa) && !gUbwcSlots[0].paired);
    d.flip(0x80000000,12800,0,0,3200,2000,0);
    assert(!d.tbScaledActive && !d.tbUbwcActive && registers[0x4024/4]==12800);
    // A later scaled alias must override an earlier DPUQ hit, including while
    // the registry lock was dropped to map a companion.
    uint64_t page=0x90000000u;
    aliasDuringMap=true;
    assert(tb710fu_dpu_pair_ubwc_companion(pa,&page,1,512,256,64,4096)==-1);
    assert(!tb710fu_dpu_has_direct_surface(pa) && !gUbwcSlots[0].paired);
    assert(tb710fu_dpu_pair_ubwc_companion(pa,&page,1,512,256,64,4096)==-1);
    tb710fu_dpu_ubwc_note_slot(1,0,false);
    assert(tb710fu_dpu_has_direct_surface(pa) && !gUbwcReg[0].valid);
    puts("PASS native UBWC, slot/address reuse, 18 scaled repaints, four pipes, native restore, late pairing");
}
