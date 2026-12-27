"""Run the generated display attachment worker with a small IORegistry model."""

import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GOP = ROOT / ".work/UniXNU/drivers/GopFramebuffer/NativeLegacyDisplay.cpp"
SCRIPT = "scripts/build-tb710fu-gop-display.py"
R15 = ROOT / "tests/fixtures/R15/board-source.tar.gz"

MODEL = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
using OSReturn = int;
using wait_result_t = int;
constexpr int gIOServicePlane = 1, kIORegistryIterateRecursively = 2;
constexpr int kOSReturnSuccess = 0, kOSKextReturnStartStopError = 1;
static int fail, panels, iterators, objects, terminated;
static int OSKextLoadKextWithIdentifier(const char *) { return fail == 1 ? 2 : 0; }
static int current_thread() { return 0; }
static void thread_terminate(int) { ++terminated; }
static void IOLog(const char *, ...) {}
#define OSDynamicCast(type, object) dynamic_cast<type *>(object)
#define OSSafeReleaseNULL(obj) do { if(obj) obj->release(); obj=nullptr; } while(0)
struct OSObject {
    int refs = 1;
    OSObject() { ++objects; }
    virtual ~OSObject() { --objects; }
    void release() { assert(refs > 0); if (!--refs) delete this; }
};
struct OSData : OSObject {
    uint8_t bytes[256]{};
    const void *getBytesNoCopy() { return bytes; }
};
static OSData data;
static OSObject vendor, product;
struct IOService : OSObject {
    const char *name;
    OSObject *edid = nullptr, *v = nullptr, *p = nullptr;
    IOService *child = nullptr;
    explicit IOService(const char *type): name(type) {}
    ~IOService() override { if(child) child->release(); }
    const IOService *getMetaClass() { return this; }
    const char *getClassName() const { return name; }
    bool metaCast(const char *type) {
        return !strcmp(name,type) || (!strcmp(name,"AppleDisplay") && !strcmp(type,"IODisplay"));
    }
    bool panel() { return !strcmp(name,"AppleDisplay"); }
    bool init() { return fail != (panel() ? 10 : 3); }
    OSObject *getProperty(const char *key) {
        if(!strcmp(key,"NativeDisplayEDID")) return fail == 4 ? nullptr : &data;
        if(!strcmp(key,"IODisplayEDID")) return edid;
        if(!strcmp(key,"DisplayVendorID")) return v;
        assert(!strcmp(key,"DisplayProductID")); return p;
    }
    OSObject *copyProperty(const char *key) {
        OSObject *val = getProperty(key);
        if (val) ++val->refs;
        return val;
    }
    bool setProperty(const char *key, OSObject *val) {
        if(!strcmp(key,"IODisplayEDID")) {
            if (fail == (panel() ? 11 : 16)) return false;
            edid = val;
        } else if(!strcmp(key,"DisplayVendorID")) {
            if (fail == 12) return false;
            v = val;
        } else {
            assert(!strcmp(key,"DisplayProductID"));
            if (fail == 13) return false;
            p = val;
        }
        return true;
    }
    bool setProperty(const char *key, unsigned long long n, unsigned width) {
        assert(width == 32 && !panel());
        if(!strcmp(key,"DisplayVendorID")) { assert(n == 0x30ae); if(fail != 17) v = &vendor; }
        else { assert(!strcmp(key,"DisplayProductID") && n == 0x710f); p = &product; }
        return true;
    }
    void setName(const char *s) { assert(!strcmp(s,"NativeDisplay") && !panel()); }
    bool attach(IOService *parent) {
        if (fail == (panel() ? 14 : 5)) return false;
        assert(!parent->child);
        if(panel()) assert(parent->metaCast("IODisplayConnect"));
        parent->child = this; ++refs;
        if (fail == 8 && !panel()) child = new IOService("IODisplay");
        return true;
    }
};
using IORegistryEntry = IOService;
struct IORegistryIterator : OSObject {
    IOService *cursor;
    explicit IORegistryIterator(IOService *root): cursor(root->child) { ++iterators; }
    ~IORegistryIterator() override { --iterators; }
    static IORegistryIterator *iterateOver(IOService *root, int plane, int options) {
        assert(plane == gIOServicePlane && options == kIORegistryIterateRecursively);
        return fail == 6 ? nullptr : new IORegistryIterator(root);
    }
    IORegistryEntry *getNextObject() {
        auto *e = cursor; if(e) cursor=e->child; return e;
    }
    bool isValid() { return fail != 7; }
};
struct OSMetaClass {
    static OSObject *allocClassWithName(const char *key) {
        if(!strcmp(key,"IODisplay")) return fail == 15 ? new IOService(key) : nullptr;
        if(!strcmp(key,"IODisplayConnect")) return fail == 2 ? nullptr : new IOService(key);
        assert(!strcmp(key,"AppleDisplay")); ++panels;
        assert(data.refs == 2 && vendor.refs == 2 && product.refs == 2);
        if(fail == 9) return nullptr;
        return new IOService(fail == 18 ? "unrelated" : key);
    }
};
struct NativeLegacyDisplay : IOService {
    NativeLegacyDisplay(): IOService("IOMobileFramebufferLegacy") {}
@WORKER@
};
int main() {
    data.bytes[8]=0x30; data.bytes[9]=0xae; data.bytes[10]=0x0f; data.bytes[11]=0x71;
    data.bytes[160]=0x71; // the second EDID block must not be replaced
    for(fail=0;fail<=18;++fail) {
        auto *fb=new NativeLegacyDisplay;
        ++fb->refs; panels=0;
        NativeLegacyDisplay::attachDisplayObject(fb,0);
        assert(terminated == fail+1 && fb->refs==1 && !iterators);
        auto *nub=fb->child;
        if(fail>=1 && fail<=5) assert(!nub && !panels);
        else if(fail==15) assert(nub && nub->metaCast("IODisplay") && !panels);
        else {
            assert(nub && nub->metaCast("IODisplayConnect") && !nub->metaCast("IODisplay"));
            assert(nub->refs==1);
            if(fail==8) assert(nub->child && !panels);
            else if(!fail && @UPDATED@) {
                auto *panel=nub->child;
                assert(panels==1 && panel && panel->refs==1 && panel->metaCast("IODisplay"));
                assert(panel->edid==nub->edid && panel->edid==&data && data.bytes[160]==0x71);
                assert(panel->v==nub->v && panel->p==nub->p);
            } else {
                assert(!nub->child);
                if(fail==6 || fail==7 || fail==16 || fail==17) assert(!panels);
            }
        }
        fb->release(); assert(objects==3);
        assert(data.refs == 1 && vendor.refs == 1 && product.refs == 1);
    }
}
"""


EDID_MODEL = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include "GopDisplayTraits.h"
static uint8_t initial[128], published[256];
struct OSData {
    static OSData *withBytes(const uint8_t *bytes, size_t length) {
        assert(length == sizeof(initial));
        memcpy(initial, bytes, length);
        return nullptr;
    }
};
@INITIAL@
static unsigned hz;
static unsigned native_legacy_scanout_hz() { return hz; }
static unsigned native_legacy_vblank_hz() { return hz; }
static void PE_parse_boot_argn(const char *, unsigned *, size_t) {}
constexpr int kIOReturnSuccess = 0;
static int getDotPitch(uint32_t *pitch) { *pitch = 340; return kIOReturnSuccess; }
static void containerID(uint8_t *id) { for (unsigned i=0; i<16; ++i) id[i]=i+1; }
@PUBLISH@
    memcpy(published, edid, sizeof(published));
}
static void checksum(const uint8_t *data, unsigned length) {
    unsigned sum = 0;
    for (unsigned i=0; i<length; ++i) sum += data[i];
    assert((sum & 255u) == 0);
}
static void base(const uint8_t *e, unsigned extensions) {
    checksum(e,128);
    assert((e[8]<<8 | e[9]) == 0x30ae);
    assert((e[10] | e[11]<<8) == 0x710f);
    assert(e[126] == extensions && !memcmp(e+77,"TB710FU",7));
    assert((e[56] | (e[58] & 0xf0)<<4) == 3200);
    assert((e[59] | (e[61] & 0xf0)<<4) == 2000);
}
int main() {
    tb710fu_display_edid();
    base(initial,0);
    const unsigned rates[] = {60,120,144};
    for (unsigned rate : rates) {
        hz = rate;
        publishDisplayContainer(3200,2000);
        base(published,1);
        const auto *x = published + 128;
        checksum(x,128);
        assert(x[0]==0x70 && x[2]==(rate>60 ? 65 : 19));
        checksum(x+1,5+x[2]);
        for (unsigned i=0; i<16; ++i) assert(x[8+i]==i+1);
        if (rate>60) {
            assert(x[24]==0x22 && x[47]==0x22);
            assert(bool(x[30]&128)==(rate==120) && bool(x[53]&128)==(rate==144));
        }
    }
}
"""


@unittest.skipUnless(GOP.is_file(), "pinned GopFramebuffer source absent")
class PassiveDisplay(unittest.TestCase):
    def test_boot_and_published_edid(self):
        build = runpy.run_path(str(ROOT / SCRIPT))
        abi = json.loads((ROOT / "scripts" / build["FIXTURE"]).read_bytes())
        boot = (ROOT / "package/GopDisplayStart.cpp").read_text()
        initial = boot[boot.index("static OSData *tb710fu_display_edid("):
                       boot.index('extern "C" void tb710fu_gop_meta_init(')]
        code = build["transform_display"](GOP)
        i = code.index("    void publishDisplayContainer(")
        publish = code[i:code.index("        // The display's UUID,", i)]
        with tempfile.TemporaryDirectory() as tmp:
            build["generate_traits"](Path(tmp) / "GopDisplayTraits.h", abi, [0], {})
            src = Path(tmp) / "edid.cpp"
            src.write_text(EDID_MODEL.replace("@INITIAL@", initial).replace("@PUBLISH@", publish))
            self.compile_and_run(src)

    @staticmethod
    def compile_and_run(src):
        exe = src.with_suffix(".exe")
        subprocess.run([*shlex.split(os.environ.get("CXX", "c++")), "-std=c++17",
                        "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)

    def replay(self, transform, updated):
        code = transform(GOP)
        start = code.index("    static void attachPassiveDisplay(" if updated
                           else "    static void attachDisplayObject(")
        worker = code[start:code.index("\n    }", code.index("thread_terminate(current_thread());", start)) + 6]
        for forbidden in ("->probe(", "->start(", "->registerService(", "->stop(", "->detach("):
            self.assertNotIn(forbidden, worker)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "worker.cpp"
            src.write_text(MODEL.replace("@WORKER@", worker).replace("@UPDATED@", str(int(updated))))
            self.compile_and_run(src)

    def test_current(self):
        self.replay(runpy.run_path(str(ROOT / SCRIPT))["transform_display"], True)

    @unittest.skipUnless(R15.is_file(), "R15 source archive absent")
    def test_r15(self):
        with tarfile.open(R15) as archive:
            source = archive.extractfile(SCRIPT).read()
        self.assertEqual(sha256(source).hexdigest(),
                         "0bbec67ab455b407c7f370ca5b12d109984ab084abac94cc918a8a829be9cd53")
        tree = ast.parse(source)
        tree.body = [fn for fn in tree.body if isinstance(fn, ast.FunctionDef) and fn.name == "transform_display"]
        ns = {}
        exec(compile(tree, SCRIPT, "exec"), ns)
        self.replay(ns["transform_display"], False)


if __name__ == "__main__":
    unittest.main()
