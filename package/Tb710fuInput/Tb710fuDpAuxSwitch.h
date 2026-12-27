// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

#include <stdint.h>

// Register facts: tb710fu-linux 4d044107 wcd939x-usbss.c (paging, switch
// fields and settling), SM8650 e39bf703 wcd-usbss-{registers,reg-masks}.h,
// wcd-usbss-regmap.c and wcd939x-i2c.c (revision and MG status), display
// 38d50357 dp_aux.c (CC1/CC2). The SBU fields and sequence also match
// OnePlus 8ba1bacd UsbssSwitch.h::routeAux. Never change USB D+/D- or power.
namespace Tb710fuDpAux {

// The caller serializes the whole operation on the board's 0x0e device.
struct Bus {
    void *ctx;
    bool (*read)(void *, uint8_t, uint8_t *);
    bool (*write)(void *, uint8_t, uint8_t);
    void (*delayUs)(unsigned);
    void (*beforeUndo)(void *) = nullptr;
};

struct State {
    uint8_t page, revision, route;
    bool pagePending, enableAttempted;
    bool padPagePending;
    uint8_t saved[5], changed;
};

static inline bool matches(const Bus &b, uint8_t reg, uint8_t mask, uint8_t value) {
    uint8_t v;
    return b.read(b.ctx, reg, &v) && (v & mask) == value;
}

static inline bool enter(State &s, const Bus &b) {
    if (!b.read(b.ctx, 0, &s.page) || s.page > 4) return false;
    if (s.page == 4) return true;
    s.pagePending = true; // even a failed transfer might have taken effect
    return b.write(b.ctx, 0, 4) && matches(b, 0, 0xff, 4);
}

static inline bool leave(State &s, const Bus &b, bool requireAck = false) {
    if (!s.pagePending) return true;
    uint8_t page;
    if (!b.read(b.ctx, 0, &page)) return false;
    if (page != s.page) {
        if (page != 4) return false; // another selector value is not ours
        const bool ok = b.write(b.ctx, 0, s.page);
        if (!matches(b, 0, 0xff, s.page)) return false;
        if (!ok && requireAck) return false;
    }
    s.pagePending = false;
    return true;
}

struct Snapshot {
    uint8_t revision, enable, select, status;
};

static inline bool inspect(const Bus &b, Snapshot &v) {
    // Known digital family defaults, revisions 1.x and 2.0 only. Check
    // actual USB switch closure as well as manual, awake USB mode.
    return matches(b, 0, 0xff, 4) && matches(b, 0x38, 0xff, 0) &&
           b.read(b.ctx, 0x39, &v.revision) && v.revision <= 1 &&
           matches(b, 0x3a, 0xff, 1) && matches(b, 0x3b, 0xff, 3) &&
           matches(b, 0x13, 3, 1) && matches(b, 0x19, 0x17, 5) &&
           matches(b, 0x06, 0xff, 0x09) &&
           b.read(b.ctx, 0x07, &v.status) && !(v.status & 0x33) &&
           b.read(b.ctx, 0x04, &v.select) && (v.select & 0x3f) == 0x14 &&
           b.read(b.ctx, 0x03, &v.enable) && (v.enable & 0x9f) == 0x98;
}

// Only these masked fields are part of the AUX path. Index 0 is on page
// four. The two MG bias and two AUXP controls are on page zero.
struct Field { uint8_t reg, mask, value; };
constexpr Field pads[] = {
    {0x05, 0x01, 0x00}, {0x25, 0x08, 0x08}, {0x29, 0x08, 0x08},
    {0x81, 0x07, 0x05}, {0x80, 0xe0, 0xe0},
};

static inline bool setField(State &s, const Bus &b, unsigned i, bool (*current)()) {
    const auto &f = pads[i];
    const uint8_t bit = uint8_t(1u << i);
    if (!current && !(s.changed & bit)) return true;
    uint8_t v;
    if (!b.read(b.ctx, f.reg, &v)) return false;
    const uint8_t old = v & f.mask;
    if (current) {
        if (old == f.value) return true;
        if (!current()) return false;
        s.saved[i] = old;
        s.changed |= bit; // a lost ACK does not prove the write was lost
    } else if (old != s.saved[i] && old != f.value) {
        return false; // another user changed the field
    }
    const uint8_t target = current ? f.value : s.saved[i];
    if (old != target) {
        const bool ack = b.write(b.ctx, f.reg, uint8_t((v & ~f.mask) | target));
        if ((current && !ack) || !matches(b, f.reg, f.mask, target)) return false;
    }
    if (!current) s.changed &= uint8_t(~bit);
    return true;
}

static inline bool returnToSwitchPage(State &s, const Bus &b) {
    if (!s.padPagePending) return true;
    uint8_t page;
    if (!b.read(b.ctx, 0, &page)) return false;
    if (page != 4) {
        if (page != 0) return false;
        const bool ack = b.write(b.ctx, 0, 4);
        if (!matches(b, 0, 0xff, 4)) return false;
        s.padPagePending = false;
        return ack;
    }
    s.padPagePending = false;
    return true;
}

static inline bool configurePads(State &s, const Bus &b, bool (*current)()) {
    if (current && !setField(s, b, 0, current)) return false;
    if (current || (s.changed & 0x1eu)) {
        if (!matches(b, 0, 0xff, 4) || (current && !current())) return false;
        s.padPagePending = true;
        if (!b.write(b.ctx, 0, 0) || !matches(b, 0, 0xff, 0)) return false;
        for (unsigned n = 1; n < 5; ++n)
            if (!setField(s, b, current ? n : 5 - n, current)) return false;
        if (!returnToSwitchPage(s, b)) return false;
    }
    return current || setField(s, b, 0, nullptr);
}

static inline bool undoRoute(State &s, const Bus &b) {
    Snapshot v;
    if (!inspect(b, v) || v.revision != s.revision) return false;
    if (v.enable & 0x60) {
        if (!s.enableAttempted || (v.enable & 0x60) != 0x60 ||
            (v.select & 0xc0) != s.route) return false;
        b.write(b.ctx, 0x03, v.enable & 0x9f);
        b.delayUs(35);
        if (!inspect(b, v) || v.revision != s.revision) return false;
    }
    if ((v.enable & 0x60) || v.status) return false;
    s.enableAttempted = false;
    if (v.select & 0xc0) {
        if ((v.select & 0xc0) != s.route) return false;
        b.write(b.ctx, 0x04, v.select & 0x3f);
        if (!inspect(b, v) || v.revision != s.revision || v.status ||
            (v.enable & 0x60) || (v.select & 0xc0)) return false;
    }
    s.route = 0;
    return true;
}

static inline bool restore(State &s, const Bus &b) {
    if (!returnToSwitchPage(s, b)) return false;
    if (!s.route && !s.changed) return leave(s, b);
    // When a page restore fails, undo the switch while page 4 is accessible.
    if (s.pagePending) {
        uint8_t page;
        if (!b.read(b.ctx, 0, &page)) return false;
        if (page == s.page) s.pagePending = false;
        else if (page != 4) return false;
    }
    bool done = (s.pagePending || enter(s, b)) && (!s.route || undoRoute(s, b));
    if (done && s.changed) {
        Snapshot v;
        done = inspect(b, v) && v.revision == s.revision && !v.status &&
               !(v.enable & 0x60) && !(v.select & 0xc0) && configurePads(s, b, nullptr);
    }
    if (!returnToSwitchPage(s, b)) return false;
    return leave(s, b) && done;
}

static inline bool setRoute(State &s, const Bus &b, bool reverse, bool (*current)()) {
    Snapshot v;
    if (!inspect(b, v) || v.status || (v.enable & 0x60) || (v.select & 0xc0) ||
        !current()) return false;
    s.revision = v.revision;
    if (!configurePads(s, b, current) || !current() || !inspect(b, v) ||
        v.revision != s.revision || v.status || (v.enable & 0x60) || (v.select & 0xc0) ||
        !current()) return false;
    s.route = reverse ? 0x80 : 0x40;
    if (!b.write(b.ctx, 0x04, v.select | s.route) ||
        !inspect(b, v) || v.revision != s.revision || v.status ||
        (v.select & 0xc0) != s.route || (v.enable & 0x60) || !current()) return false;
    s.enableAttempted = true;
    if (!b.write(b.ctx, 0x03, v.enable | 0x60)) return false;
    b.delayUs(15);
    return inspect(b, v) && v.revision == s.revision && (v.enable & 0x60) == 0x60 &&
           (v.select & 0xc0) == s.route && v.status == (reverse ? 0x84 : 0x48);
}

// 1: acquired and verified, 0: untouched or fully undone, -1: retry restore.
static inline int claim(State &s, const Bus &b, bool reverse, bool (*current)()) {
    if (s.route || s.pagePending || s.padPagePending || s.changed) return -1;
    if (!current || !current()) return 0;
    // Prove we can get back to the original page before touching any switch.
    if (enter(s, b) && (!s.pagePending || (leave(s, b, true) && current() && enter(s, b))) &&
        setRoute(s, b, reverse, current) && leave(s, b, true) && current())
        return 1;
    // Preserve the failed readback before rollback inspects the switch again.
    if (b.beforeUndo) b.beforeUndo(b.ctx);
    return restore(s, b) ? 0 : -1;
}

} // namespace Tb710fuDpAux
