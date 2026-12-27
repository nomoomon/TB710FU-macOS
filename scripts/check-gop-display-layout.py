#!/usr/bin/env python3
"""Host checks for plane bounds, vblank timing and generated scanout use."""
import ast
import importlib.util
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TEST = ROOT / 'scripts/tests/gop_display_layout_test.c'
HEADER = ROOT / 'package/GopDisplayLayout.h'
UPSTREAM = ROOT / '.work/UniXNU/drivers/GopFramebuffer/NativeLegacyDisplay.cpp'
GENERATOR = ROOT / 'scripts/build-tb710fu-gop-display.py'


def load_generator():
    spec = importlib.util.spec_from_file_location('tb710fu_gop_display_build', GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_generated_display():
    if not UPSTREAM.is_file():
        raise SystemExit(f'pinned display source is unavailable: {UPSTREAM}')
    transformed = load_generator().transform_display(UPSTREAM)
    direct_flip = 'flip(planeIova,uint32_t(sourceStride),srect[0],srect[1],srect[2],srect[3],slot)'
    required = (
        '#include "GopDisplayLayout.h"',
        '#include "GopDisplayTiming.h"',
        '#include "NativeLatchSchedule.h"',
        'bool hasBrightness=false;',
        'if(status==kIOReturnSuccess && hasBrightness)tb710fu_backlight_submit_native(nits);',
        'native_latch::planArm(cfg,edge,latchStart,fresh)',
        'if(plan.coarseWake)latchTimer->wakeAtTime(plan.deadline)',
        'tb710fu_vsync_tick(now,edge,vsyncInterval,lastVsync,&vsyncNext)',
        'native_legacy_vsync_notify(this,stamp,continuous-(now-stamp),effInterval)',
        'tbApplyVigScaling(fw,fh,sx,sy,sw,sh)',
        'tb710fu_dpu_ubwc_note_slot(pick,0,false);',
        'tb710fu_dpu_ubwc_note_slot(pick,firstPa,nativeSize);',
        'tbRestoreVigScaling()',
        'native_legacy_copy_scaled_scanout(',
        'native_adreno_display_fence_wait()',
        'getDigitalModeBlock(task_t,uint32_t block',
        'tbCommitPendingSwap(request)',
        'setProperty("PreferredTimingElements",preferredTimings)',
        'if(latchRequest && latchTimer && mdp && tbDirectLatchReady())',
        'if(mdp[tbDirectCtlFlush[c]/4u]&tbDirectFlushMask)return false;',
        'if(pending){latchTimer->setTimeoutUS(late?8000:150);return;}',
        'if(tbActiveSwap && curSwap!=tbActiveSwap)tbActiveSwap=nullptr;',
        'if(!request->powered)tbResetInflightSwaps();',
        'if(wl->inGate())tbResetInflightSwaps();',
        'else (void)wl->runAction(&NativeLegacyDisplay::tbResetSwapsAction,this);',
        'static_cast<NativeLegacyDisplay *>(owner)->tbResetInflightSwaps();',
        'mdp[0x350acu/4u]==tbFlipFrame[0] || mdp[0x360acu/4u]==tbFlipFrame[1]',
        'tbEnsureDirectCoherent(slot,planeOffset,planeBytes);',
        'native_legacy_pages_uncached(directPages,count)',
        'bool finfoSupportIOSharedQueue() override {return false;}',
        '"Presentation_time","Presentation_delta","Requested_presentation"',
        'native_legacy_relbufinfo_notify_dispatch(this,swapID,absTs,absTs)',
        'tb710fu_period_observe(&periodEst,latchNow,lastConfirmedLatchAbs,vsyncInterval)',
        'uint64_t qFirst=slot->physical,qMid=slot->midPhysical,qLast=slot->lastPhysical;',
        'tb710fu_dpu_ubwc_get_slot_any(unsigned(idx),nullptr,nullptr,nullptr,nullptr,&key.first,&key.mid,&key.last)',
        'qFirst=comp.first;qMid=comp.mid;qLast=comp.last;',
        'if(fenceFor!=request || fenceComp!=comp)',
        'if(&native_adreno_surface_fence && stagedComp!=tbCompanionKey(slot))',
        'stagedComp=fenceComp;',
        'native_adreno_surface_fence(qFirst,qMid,qLast,&sfi)',
        'native_adreno_arm_display_watch(e1SurfTarget[0],e1SurfTarget[1],fenceTarget,useSurf)',
        'if(gopDirectPipeline)tryStageNext();',
        'if(stagedReady)flipStagedNow();',
        't[6]=(uint8_t)((preferred?0x80u:0u)|aspect);',
        'writeType7(x+24,120u,!boot144);',
        'writeType7(x+47,144u,boot144);',
        'native_legacy_surface_base_offset(surface)',
        'sourceAddress+sourceOffset',
        'sourceBytes,sourceStride,width,height',
        direct_flip,
        'sourceOffset+uint64_t(y)*shownStride',
    )
    missing = [marker for marker in required if marker not in transformed]
    if transformed.count('tbArmFirstLatch();') != 2:
        raise SystemExit('direct and staged flips must share the first latch deadline')
    if missing:
        raise SystemExit('generated scanout omits: ' + ', '.join(missing))
    # Zero nits is an explicit power-off request only when the flag is present.
    compact = ''.join(transformed.split())
    if ('if(bytes[kSwapBrightnessFlag]&1){memcpy(&nits,bytes+kSwapBrightnessNits,'
            'sizeof(nits));hasBrightness=true;}') not in compact:
        raise SystemExit('swap brightness must distinguish zero from absent')
    if ('(void)retireSwap(request,true,latchNow);if(stagedRequest){'
            'if(stagedReady)flipStagedNow();return;}transferred=false;'
            'timedKickDeferred=false;kickSwapQueue();') not in compact:
        raise SystemExit('a stale latch must not strand the next swap')
    reset = compact.split('voidtbResetInflightSwaps(){', 1)[-1].split('staticIOReturntbResetSwapsAction', 1)[0]
    for operation in ('disarmFenceWatch();', 'fenceTimer->cancelTimeout();',
                      'latchTimer->cancelTimeout();', 'latchRequest=nullptr;', 'clearStaged();',
                      'fenceFor=nullptr;', 'gpuRequest=nullptr;', 'transferred=false;',
                      'tbActiveSwap=nullptr;', 'timedKickDeferred=false;'):
        if operation not in reset:
            raise SystemExit('power-off reset omits: ' + operation)
    if 'native_legacy_swap_timeouts=native_legacy_swap_timeouts+1;tbResetInflightSwaps();' not in compact:
        raise SystemExit('timeout must use the same in-flight swap reset as power-off')
    ordered_hooks = (
        'const void *sourcePixels=(const void *)(sourceAddress+sourceOffset);',
        'flush_dcache64((addr64_t)sourcePixels,(unsigned)sourceBytes,false);',
        'const uint64_t sampleFrame=native_legacy_gop_sample_begin(',
        'const bool captureFrame=native_legacy_gop_frame_begin(',
        'if(!native_legacy_copy_scanout(',
        'if(captureFrame)native_legacy_gop_frame_abort();',
        '__asm__ volatile("dsb sy"',
        'if(sampleFrame)native_legacy_gop_sample_end(',
        'if(captureFrame)native_legacy_gop_frame_end(',
        'finishTransfer(request,false,mach_absolute_time());',
    )
    index = 0
    for hook in ordered_hooks:
        index = transformed.find(hook, index)
        if index == -1:
            break
        index += len(hook)
    if index == -1:
        raise SystemExit('pixel observation must surround the CPU copy and finish before the swap retires')

    direct_order = (
        'const bool directScanout=',
        '!directScanout && !native_legacy_prepare_scanout()',
        'if(directScanout) {',
        'const int slot=directSlot(surface,memory);',
        'if(!gpuWrote(request,slot>=0?&directSlots[slot]:nullptr)) {transferred=true;return;}',
        direct_flip,
    )
    index = 0
    for marker in direct_order:
        position = transformed.find(marker, index)
        if position < 0:
            raise SystemExit('direct scanout must check the fence before flipping')
        index = position + len(marker)
    direct_start = transformed.find('if(directScanout) {')
    flip_pos = transformed.find(direct_flip, direct_start)
    if 'native_legacy_prepare_scanout()' in transformed[direct_start:flip_pos]:
        raise SystemExit('direct scanout must not busy-spin in native_legacy_prepare_scanout before flip')
    return len(required) + 2


def scaled_replay():
    display = load_generator().transform_display(UPSTREAM)
    support = (ROOT / 'package/GopDisplaySupport.cpp').read_text(encoding='utf-8')
    source = (TEST.parent / 'gop_display_scaled_test.cpp').read_text(encoding='utf-8')

    def section(text, start, stop):
        at = text.index(start)
        return text[at:text.index(stop, at)]

    registry = (
        section(support, 'constexpr unsigned kUbwcSlots', 'int ubwcModeSysctl') +
        section(support, 'extern "C" void tb710fu_dpu_ubwc_note_slot', '/* Strong consumer-side hooks') +
        section(support, 'extern "C" void native_adreno_clear_ubwc_by_companion', 'extern "C" uint32_t tb710fu_dpu_ubwc_static_ctrl')
    )
    source = source.replace('// @registry', registry.replace('__asm__ volatile("dsb sy" ::: "memory");', ''))
    # Use the exact post-recordSurfaceWrites submission hook from the GPU generator.
    gpu = ast.parse((ROOT / 'scripts/build-tb710fu-a750.py').read_text(encoding='utf-8'))
    hook, = (n.value for n in ast.walk(gpu) if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and 'recordSurfaceWrites(job->writes,' in n.value and 'tb710fu_dpu_ubwc_note_gpu_write(' in n.value)
    source = source.replace('// @submit', hook)
    binding = section(display, 'uint32_t panelW=0,panelH=0;', 'native_legacy_direct[1]=')
    fields = section(display, 'struct TbDirectPipe {', 'void tbProbeDirectPipes()')
    methods = section(display, 'void tbRestoreVigScaling()', 'int directSlot(')
    methods = methods.replace('__asm__ volatile("dsb sy" ::: "memory");', '')
    # Replay both sides of a delayed latch. Keep real surface identity and
    # completion comparisons, omit tracing and timer scheduling after done.
    fence = section(display, 'bool gpuWrote(const OriginalLegacySwapRequest *request,const DirectSlot *slot=',
                    '        if(done) {')
    fence = fence.replace('const FenceCheck check=tbFenceCheck;tbFenceCheck=OtherCheck;', '')
    fence += 'assert((qCompSlot>=0)==(qCompFirst!=0) && qCompFirst==fenceComp.first);\n'
    # Keep the real successful completion branch through try_mark_written.
    marker = display.index('        if(done) {', display.index('bool gpuWrote(const OriginalLegacySwapRequest *request,const DirectSlot *slot='))
    fence += display[marker:display.index('            disarmFenceWatch();', marker)]
    fence += 'fenceFor=nullptr;}\nreturn done;}\n'
    staged = section(display, 'void flipStagedNow()', 'void tryStageNext()')
    staged = staged.replace('&native_adreno_surface_fence &&', 'hasSurfaceFence &&')
    source = source.replace('// @key', section(display, 'struct TbCompanionKey {', 'uint32_t e1SurfTarget['))
    source = source.replace('// @fence', fence.replace('&native_adreno_surface_fence', 'surfaceFence')
                            .replace('&native_adreno_fences_detail', 'detailFence')
                            .replace('&native_adreno_fences', 'globalFence'))
    source = source.replace('// @staged', staged)
    return source.replace('// @bind', binding).replace('// @fields', fields).replace('// @methods', methods)


def main():
    compiler = os.environ.get('CC') or shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    cxx = os.environ.get('CXX') or shutil.which('c++') or shutil.which('g++') or shutil.which('clang++')
    zig = shutil.which('zig')
    if not (compiler and cxx) and not zig:
        raise SystemExit('no C and C++ compilers found (gcc/clang/zig)')
    generated = check_generated_display()
    print(f'PASS generated display checks={generated}')
    with tempfile.TemporaryDirectory(prefix='tb710fu-gop-layout-') as temporary:
        replay = Path(temporary) / 'scaled.cpp'
        replay.write_text(scaled_replay(), encoding='utf-8')
        for src, cc, std in ((TEST, compiler, 'c11'), (replay, cxx, 'c++17')):
            binary = Path(temporary) / (src.stem + ('.exe' if os.name == 'nt' else ''))
            command = ([cc] if Path(cc).is_file() else shlex.split(cc)) if cc else [zig, 'cc']
            subprocess.run([*command, '-std=' + std, '-Wall', '-Wextra', '-Werror',
                            '-I', str(HEADER.parent), str(src), '-o', str(binary)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == '__main__':
    main()
