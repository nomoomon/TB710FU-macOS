"""Exercise the board's actual GPU provider attachment and cleanup sequence."""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / 'package/Tb710fuA750/Tb710fuA750Driver.cpp'

HARNESS = r"""
#include <cassert>

enum { kIOReturnSuccess, kIOReturnNotAttached, kIOReturnIOError, publishFailed };
enum { TB_CP_RBBM_INT_CLEAR_CMD, TB_CP_RBBM_INT_0_MASK, TB_CP_A750_GPU_IRQ_MASK };
struct IOService {} provider;
bool gGraphicsLive, missing, refuse, published;
int publishError, failAt, calls;
int program() { return ++calls == failAt; }
struct { int cookie; int barrier(int) { return program(); } } io;
int cpWrite32(decltype(io)*, int, int) { return program(); }
#define native_adreno_publish(...) (published = !publishError, publishError)
IOService *native_adreno_published_service() {
    assert(published);
    return missing ? nullptr : &provider;
}
struct Accelerator {
    IOService *parent;
    int attachments, releases, registrations, detaches;
    bool attach(IOService *p) {
        assert(published && p == &provider && !parent);
        ++attachments;
        if (refuse) return false;
        parent = p;
        return true;
    }
    void detach(IOService *p) { assert(parent && parent == p); parent = nullptr; ++detaches; }
    void release() { assert(!parent); ++releases; }
    void registerService() { assert(parent == &provider && gGraphicsLive); ++registrations; }
} instance, *gAccelerator;

int start(Accelerator *accel) {
    int kr;
    /* BOARD */
    return kr;
}
int main() {
    publishError = publishFailed;
    assert(start(&instance) == publishFailed && !instance.attachments && instance.releases == 1);
    publishError = 0;
    missing = true;
    assert(start(&instance) == kIOReturnNotAttached && !instance.attachments && instance.releases == 2);
    missing = false;
    refuse = true;
    assert(start(&instance) == kIOReturnNotAttached && !instance.detaches && instance.releases == 3);
    refuse = false;
    for (failAt = 1; failAt <= 3; ++failAt) {
        calls = 0;
        assert(start(&instance) == kIOReturnIOError && !gGraphicsLive && !gAccelerator);
        assert(instance.detaches == failAt && instance.releases == 3 + failAt);
        assert(!instance.registrations && !instance.parent);
    }
    failAt = calls = 0;
    assert(start(&instance) == kIOReturnSuccess && gGraphicsLive && gAccelerator == &instance);
    assert(instance.parent == &provider && instance.registrations == 1 && instance.releases == 6);
}
"""


class GpuProviderTest(unittest.TestCase):
    def test_published_gpu_owns_accelerator(self):
        source = DRIVER.read_text(encoding='utf-8')
        start = source.index('kr = native_adreno_publish(vm,')
        end = source.index('__atomic_store_n(&gGpuIrqReady', start)
        with tempfile.TemporaryDirectory() as tmp:
            cpp = Path(tmp) / 'provider.cpp'
            exe = Path(tmp) / ('provider.exe' if os.name == 'nt' else 'provider')
            cpp.write_text(HARNESS.replace('/* BOARD */', source[start:end]), encoding='utf-8')
            subprocess.run([*shlex.split(os.environ.get('CXX', 'c++')),
                            *shlex.split(os.environ.get('CXXFLAGS', '')),
                            '-std=c++17', '-Wall', '-Wextra', '-Werror',
                            str(cpp), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    unittest.main()
