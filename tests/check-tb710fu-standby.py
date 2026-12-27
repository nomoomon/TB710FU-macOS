"""Replay the generated sleep conditions with the real board key filter."""
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def main(source):
    build = runpy.run_path(str(ROOT / "scripts/build-tb710fu-armcpu.py"))
    generated = build["transform_armcpu"](source.read_text())
    tick, = re.findall(r"const uint64_t tickTicks = (.*);", generated)
    guard, = re.findall(r"if \((.*\(keep\[intid / 32\] & bit\).*)\) \{", generated)
    with tempfile.TemporaryDirectory() as tmp:
        test = Path(tmp) / "standby.cpp"
        exe = Path(tmp) / ("standby.exe" if os.name == "nt" else "standby")
        test.write_text(HARNESS.replace("@TICK@", tick).replace("@GUARD@", guard))
        cxx = shlex.split(os.environ.get("CXX", "c++"))
        flags = shlex.split(os.environ.get("CXXFLAGS", ""))
        subprocess.run([*cxx, "-std=c++17", *flags, "-UNDEBUG", "-I", str(ROOT),
                        str(test), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


HARNESS = r"""
#include "package/Tb710fuInput/Tb710fuStandby.h"
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <initializer_list>

struct Board { bool should_wake; };
static unsigned periodMs(const Board *board) {
    constexpr uint64_t gCounterHz = 19200000;
    const uint64_t ticks = @TICK@;
    return ticks * 1000 / gCounterHz;
}

static bool canMask(uint32_t intid, unsigned words) {
    const uint32_t bit = 1u << (intid % 32);
    struct Mask {
        unsigned size;
        uint32_t operator[](unsigned word) const {
            assert(word > 0 && word < size);
            return UINT32_MAX;
        }
    } keep{words};
    return @GUARD@;
}

int main() {
    Board on{true}, off{false};
    unsigned step = periodMs(&on);
    assert(step == 20 && !periodMs(&off) && !periodMs(nullptr));
    for (unsigned phase = 0; phase < step; ++phase) {
        for (unsigned duration : {40u, 60u, 80u, 100u, 500u}) {
            Tb710fuWakeFilter key{};
            assert(!key.sample(true, false));
            bool woke = false;
            for (unsigned t = phase; t < duration; t += step)
                woke |= key.sample(true, true);
            assert(woke);
        }
    }
    for (unsigned id = 0; id < (1u << 24); ++id) {
        // The wait loop skips the special and reserved IDs before this guard.
        if (id >= 1020 && id < 8192) continue;
        assert(canMask(id, 32) == (id >= 32 && id < 1020));
        assert(canMask(id, 8) == (id >= 32 && id < 256));
    }
    std::puts("PASS generated standby timer, short presses at every phase and SPI bounds");
}
"""


if __name__ == "__main__":
    main(Path(sys.argv[1]))
