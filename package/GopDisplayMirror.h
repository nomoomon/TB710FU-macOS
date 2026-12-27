// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included once by GopDisplaySupport.cpp. The framebuffer publishes a reference
// under its work-loop gate. Only the separate worker ever maps or scales pixels.
#pragma once

extern "C" void tb710fu_dp_display_power(int) __attribute__((weak_import));
extern "C" bool tb710fu_gop_mirror_fence(const uint64_t *, uint32_t, uint32_t, uint32_t, uint32_t *, bool *);
extern "C" {
unsigned tb710fu_gop_mirror_session = 0;
uint64_t tb710fu_gop_mirror_published = 0;
}

namespace GopMirror {
// Display_Reserved (MemoryMapLib.c), identity-mapped page by page by UFS
// 0012 / Tb710fuDpuTables.inc. Leave GOP and dsiCmdBuffer's next page intact.
// The GPU ABI's 0002 maps this reservation write-combining, not cacheable RAM.
constexpr uint32_t kSplash = 0xd5100000u, kEnd = 0xd7c00000u;
constexpr uint32_t kPanelW = 3200, kPanelH = 2000, kPanelBytes = kPanelW * kPanelH * 4;
constexpr uint32_t kSlotBytes = 8u << 20, kBase = kEnd - 2u * kSlotBytes;
static_assert(kSplash + kPanelBytes + 0x4000u <= kBase, "overlaps DSI command buffer");
static_assert(1920u * 1080u * 4u <= kSlotBytes, "DP frame exceeds slot");

using Sink = bool (*)(uint32_t);
struct Write {
    uint64_t serial;
    uint32_t fence, ring, recovery;
    const void *vm;
    uint64_t queue;
};
struct Target {
    uint64_t pages[4];  // first, middle, last and imported length (4 KiB pages)
    Write write;
};
struct Binding {
    const void *descriptor, *client;
    uint64_t anchor, pages[4];
    uint64_t after, confirmed;
};
struct Frame {
    OSObject *surface;
    IOMemoryDescriptor *memory;
    IOMemoryMap *copy;
    uint64_t offset;
    uint32_t stride, x, y, w, h;
    bool uncached;
    uint64_t pages[4], companion[3], flipSerial;
    Write write;
    void retain() const {
        if (surface) surface->retain();
        if (memory) memory->retain();
        if (copy) copy->retain();
    }
    void release() const {
        if (memory) memory->release();
        if (copy) copy->release();
        if (surface) surface->release();
    }
};

struct CachedView {
    IOMemoryDescriptor *memory;
    IOMemoryMap *view;
};
struct Mirror {
    IOLock *frames;  // only the latest reference, generation and link state
    IOLock *writer;  // worker and plug/unplug only, never taken on a flip
    thread_call_t work;
    Frame latest;
    uint64_t epoch;
    const void *reading;
    bool readingCopy;
    bool waitingForFrame;
    unsigned connection, cursor, used, bindingCursor;
    uint64_t serial;
    Target targets[64];
    Binding bindings[16];
    bool panel;
    Sink sink;
    IOMemoryMap *buffers;
    CachedView views[4];
    unsigned evict, back, width, height, retries;
    uint32_t columns[1920];
};
static Mirror g = {};
static int sessionSysctl(struct sysctl_oid *oid, void *, int, struct sysctl_req *req)
{
    int value = static_cast<int>(__atomic_load_n(&tb710fu_gop_mirror_session, __ATOMIC_ACQUIRE));
    return sysctl_handle_int(oid, &value, 0, req);
}
static bool initialized() { return __atomic_load_n(&g.frames, __ATOMIC_ACQUIRE) != nullptr; }

// The GPU's surfaceFenceProgress skips finished jobs. Retain a bounded
// history of complete submissions, never the jobs or their allocations.
extern "C" void tb710fu_gop_mirror_submit(unsigned session, const unsigned long long (*keys)[4],
                                           unsigned count, bool complete, unsigned fence,
                                           unsigned ring, unsigned recovery, const void *vm, unsigned long long queue)
{
    IOLockLock(g.frames);
    if (g.sink && session == g.connection) {
        if (!complete || !fence || ring > 1) {
            g.used = 0;
            if (g.reading) ++g.epoch;
            if (g.latest.memory) g.waitingForFrame = true;
        } else {
            const Write write = {++g.serial, fence, ring, recovery, vm, queue};
            for (unsigned k = 0; k < count; ++k) {
                const auto &p = keys[k];
                g.targets[g.cursor++ % 64u] = {{p[0], p[1], p[2], p[3]}, write};
                if (g.used < 64u) ++g.used;
            }
            __atomic_store_n(&tb710fu_gop_mirror_published, write.serial, __ATOMIC_RELEASE);
        }
    }
    IOLockUnlock(g.frames);
}

static void forgetLocked(Binding &b)
{
    for (unsigned i = 0; i < g.used; ++i) {
        Target &t = g.targets[(g.cursor - 1u - i) % 64u];
        if (t.pages[0] == b.pages[0]) t.write = {};
    }
    b = {};
}

static void forget(const void *descriptor, uint64_t first)
{
    if (!initialized()) return;
    IOLockLock(g.frames);
    for (auto &b : g.bindings)
        if ((descriptor && b.descriptor == descriptor) || (first && b.pages[0] == first)) forgetLocked(b);
    IOLockUnlock(g.frames);
}

// The board UserClient supplies every imported 4 KiB page, including any
// 16 KiB host-page tail. Its identity is borrowed, never dereferenced here.
static void bind(const void *client, const void *identity, uint64_t anchor, const uint64_t *pages, unsigned count)
{
    if (!initialized() || !count) return;
    const uint64_t bytes = uint64_t(count) * 4096u;
    Binding next = {identity, client, anchor, {pages[0], pages[count/2], pages[count-1], bytes}, 0, 0};
    IOLockLock(g.frames);
    next.after = g.serial;
    Binding *slot = nullptr;
    for (auto &b : g.bindings) {
        if (b.anchor == anchor || b.pages[0] == pages[0]) {
            if (b.descriptor != next.descriptor || b.client != client || b.anchor != anchor ||
                b.pages[0] != pages[0] || b.pages[1] != next.pages[1] ||
                b.pages[2] != next.pages[2] || b.pages[3] != bytes) forgetLocked(b);
            else {
                next.after = b.after;
                next.confirmed = b.confirmed;
            }
            slot = &b;
        } else if (!slot && !b.descriptor) slot = &b;
    }
    if (!slot) {
        slot = &g.bindings[g.bindingCursor++ % 16u];
        forgetLocked(*slot);
    }
    *slot = next;
    IOLockUnlock(g.frames);
}

static Write lookup(const uint64_t *pages)
{
    for (unsigned i = 0; i < g.used; ++i) {
        const Target &t = g.targets[(g.cursor - 1u - i) % 64u];
        if (t.pages[0] != pages[0]) continue;
        if (!pages[1] || !pages[2] || pages[1] != t.pages[1] || pages[2] != t.pages[2] ||
            pages[3] != t.pages[3]) return {};
        return t.write;
    }
    return {};
}

static Write snapshot(const Frame &f, bool requireResolve = false)
{
    const Write linear = lookup(f.pages);
    if (!f.companion[0]) return linear;
    for (const auto &b : g.bindings)
        if (b.anchor == f.pages[0] && b.pages[0] == f.companion[0] &&
            b.pages[1] == f.companion[1] && b.pages[2] == f.companion[2] &&
            linear.serial > b.after && (!requireResolve || b.confirmed == linear.serial) &&
            lookup(b.pages).serial == linear.serial) return linear;
    return {};
}

// A shared write set alone says nothing about whether the A2D resolve was
// encoded. The producer confirms its submitted suffix through its own BOs.
// All GPU lookups are finished before entering this lock.
static bool confirm(const void *client, const void *vm, uint64_t base, uint64_t capacity,
                    const unsigned long long (*keys)[4], unsigned fence, unsigned recovery, unsigned session)
{
    if (!initialized()) return false;
    IOLockLock(g.frames);
    const uint64_t anchor[] = {keys[0][0],keys[0][1],keys[0][2],keys[0][3]};
    const uint64_t companion[] = {keys[1][0],keys[1][1],keys[1][2],keys[1][3]};
    const Write w = lookup(anchor);
    bool accepted = false;
    if (g.sink && g.connection == session && w.serial && w.vm == vm && w.queue > base && w.queue - base < capacity &&
        w.fence == fence && w.recovery == recovery && lookup(companion).serial == w.serial) {
        for (auto &b : g.bindings) {
            if (b.client != client || b.anchor != anchor[0] || b.pages[0] != companion[0] ||
                w.serial <= b.after || lookup(b.pages).serial != w.serial) continue;
            accepted = true;
            if (b.confirmed != w.serial) {
                b.confirmed = w.serial;
                if (!g.waitingForFrame && g.latest.companion[0] == companion[0] &&
                    g.latest.pages[0] == anchor[0] && g.latest.write.serial == w.serial &&
                    snapshot(g.latest, true).serial == w.serial) thread_call_enter(g.work);
            }
            break;
        }
    }
    IOLockUnlock(g.frames);
    return accepted;
}

static void publish(Frame frame)
{
    if (!initialized()) return;
    IOLockLock(g.frames);
    const Frame old = g.latest;
    if (!g.panel || tb710fu_backlight_is_off()) frame = {};
    if (g.sink && frame.memory) frame.write = snapshot(frame);
    frame.retain();
    g.latest = frame;
    // A later write, even a complete paired write, belongs to another flip.
    g.waitingForFrame = frame.write.serial > frame.flipSerial;
    // Ordinary swaps replace the queued frame, not a complete image already
    // being scaled for another refresh domain. Blank invalidates both.
    if (!frame.memory && !frame.copy) { ++g.epoch; g.used = 0; }
    if (g.sink && !g.waitingForFrame) thread_call_enter(g.work);
    IOLockUnlock(g.frames);
    old.release();
}

static IOMemoryMap *sourceView(const Frame &f)
{
    if (!f.memory) return f.copy;
    for (auto &v : g.views) if (v.memory == f.memory) return v.view;
    // Keep the descriptor's existing cache policy, including non-cacheable
    // NativeMetal allocations. No writable alias and no physical source reads.
    IOMemoryMap *view = f.memory->map(kIOMapAnywhere | kIOMapReadOnly);
    if (!view) return nullptr;
    auto &v = g.views[g.evict++ % 4u];
    OSSafeReleaseNULL(v.view);
    OSSafeReleaseNULL(v.memory);
    f.memory->retain();
    v = {f.memory, view};
    return view;
}

static void draw(const Frame &f, uint64_t epoch)
{
    const uintptr_t base = g.buffers->getVirtualAddress() + g.back * kSlotBytes;
    auto *dst = reinterpret_cast<volatile uint32_t *>(base);
    IOMemoryMap *view = sourceView(f);
    // Mapping can sleep. The page may already have been queued for reuse.
    IOLockLock(g.frames);
    const bool invalidated = epoch != g.epoch;
    IOLockUnlock(g.frames);
    if (invalidated) return;
    const uint64_t right = uint64_t(f.x) + f.w, bottom = uint64_t(f.y) + f.h;
    if (!view || !view->getVirtualAddress() || !f.w || !f.h || !f.stride ||
        (f.offset & 3u) || (f.stride & 3u) || right > f.stride / 4u ||
        f.offset > view->getLength() || bottom > (view->getLength() - f.offset) / f.stride) {
        bzero(reinterpret_cast<void *>(base), g.width * g.height * 4u);
        return;
    }

    // The visible source rectangle is mapped by the VIGs to the whole panel.
    // Rotated, sub-destination and converted frames arrive already composed in GOP.
    unsigned w = g.width, h = w * kPanelH / kPanelW;
    if (h > g.height) { h = g.height; w = h * kPanelW / kPanelH; }
    const unsigned left = (g.width - w) / 2u, top = (g.height - h) / 2u;
    for (unsigned x = 0; x < w; ++x)
        g.columns[x] = f.x + uint32_t((uint64_t(2u*x + 1u) * f.w) / (2u*w));
    const uintptr_t src = view->getVirtualAddress() + f.offset;
    // Match the existing CPU composition path for cacheable GPU surfaces.
    // The direct-slot probe has already classified the memory page by page.
    if (f.memory && !f.uncached)
        flush_dcache64(static_cast<addr64_t>(src + uint64_t(f.y) * f.stride),
                       static_cast<unsigned>(uint64_t(f.h) * f.stride), false);
    // Margins remain black in both buffers from prepare(). The geometry of
    // the physical panel stays constant through refresh and HiDPI changes.
    for (unsigned y = 0; y < h; ++y) {
        const uint64_t row = f.y + (uint64_t(2u*y + 1u) * f.h) / (2u*h);
        const auto *from = reinterpret_cast<const uint32_t *>(src + row * f.stride);
        volatile uint32_t *to = dst + (y + top) * g.width + left;
        for (unsigned x = 0; x < w; ++x) to[x] = from[g.columns[x]];
    }
}

static void run(thread_call_param_t, thread_call_param_t)
{
    IOLockLock(g.writer);
    IOLockLock(g.frames);
    const Sink sink = g.waitingForFrame ? nullptr : g.sink;
    const uint64_t epoch = g.epoch;
    const Frame frame = g.latest;
    const bool eligible = !frame.memory ||
        ((!frame.companion[0] || frame.write.serial) && snapshot(frame, true).serial == frame.write.serial);
    if (sink) {
        frame.retain();
        g.reading = frame.memory;
        g.readingCopy = frame.copy != nullptr;
    }
    IOLockUnlock(g.frames);
    if (sink) {
        // Probe the external latch BEFORE reusing either buffer. On a still
        // desktop the final update also needs a retry after the preceding flip.
        const bool ready = sink(0);
        // A surface retain pins storage, not its contents. A producer can
        // submit another write before the next swap reaches noteScanTaken.
        uint32_t before = 0, after = 0;
        bool pending = false;
        bool current = !frame.memory || (ready && eligible &&
            tb710fu_gop_mirror_fence(frame.pages, frame.write.fence, frame.write.ring,
                                     frame.write.recovery, &before, &pending));
        if (ready && current) {
            draw(frame, epoch);
            __asm__ volatile("dsb sy" ::: "memory");
            if (frame.memory)
                current = tb710fu_gop_mirror_fence(frame.pages, frame.write.fence, frame.write.ring,
                                                  frame.write.recovery, &after, &pending) && before == after;
        }
        IOLockLock(g.frames);
        g.reading = nullptr;
        g.readingCopy = false;
        if (epoch == g.epoch && sink == g.sink) {
            if (ready && current && (!frame.memory || snapshot(frame, true).serial == frame.write.serial)) {
                if (sink(kBase + g.back * kSlotBytes)) g.back ^= 1u;
                g.retries = 0;
            } else if ((!ready || pending) && g.retries++ < 50u) {
                uint64_t delay = 0;
                nanoseconds_to_absolutetime(2000000ull, &delay);
                thread_call_enter_delayed(g.work, mach_absolute_time() + delay);
            }
        }
        IOLockUnlock(g.frames);
        frame.release();
    }
    IOLockUnlock(g.writer);
}
} // namespace GopMirror

extern "C" void tb710fu_gop_mirror_panel(IOMemoryMap *boot, bool isolated)
{
    using namespace GopMirror;
    if (!tb710fu_dp_display_power) return;
    const bool usable = isolated && boot && boot->getPhysicalAddress() == kSplash &&
                        boot->getLength() == kPanelBytes;
    // Single primary GopDisplay. Keep its small worker and locks for the
    // lifetime of the built-in driver, including reconnects and sleep.
    if (!initialized() && usable) {
        if (!g.work) g.work = thread_call_allocate_with_options(run, nullptr,
            THREAD_CALL_PRIORITY_KERNEL, THREAD_CALL_OPTIONS_ONCE);
        if (!g.writer) g.writer = IOLockAlloc();
        if (g.work && g.writer) __atomic_store_n(&g.frames, IOLockAlloc(), __ATOMIC_RELEASE);
    }
    if (!initialized()) return;
    IOLockLock(g.frames);
    const bool becameReady = usable && !g.panel;
    g.panel = usable;
    IOLockUnlock(g.frames);
    if (!usable) publish({});
    // A monitor already plugged at boot can finish training before startDirect().
    else if (becameReady && !tb710fu_backlight_is_off()) tb710fu_dp_display_power(1);
}

// noteScanTaken runs before a new direct flip (including staged swaps) or
// any CPU rewrite of GOP. A retained view keeps storage alive, but must not
// authorize presenting it a second time while it is being reused.
extern "C" void tb710fu_gop_mirror_reuse(const void *page)
{
    using namespace GopMirror;
    if (!initialized()) return;
    Frame old = {};
    IOLockLock(g.frames);
    if (page ? g.reading == page : g.readingCopy) ++g.epoch;
    if (page ? g.latest.memory == page : g.latest.copy != nullptr) {
        old = g.latest;
        if (old.write.serial && old.companion[0]) {
            for (auto &b : g.bindings)
                if (b.anchor == old.pages[0] && b.pages[0] == old.companion[0] && b.after < old.write.serial)
                    b.after = old.write.serial;
        }
        g.latest = {};
        // A queued retry must not treat a cancelled reference as an explicit blank.
        g.waitingForFrame = true;
    }
    IOLockUnlock(g.frames);
    old.release();
}

extern "C" void tb710fu_gop_mirror_frame(OSObject *surface, IOMemoryDescriptor *memory, IOMemoryMap *copy,
                                          uint64_t offset, uint32_t stride, const uint32_t *rect, bool uncached,
                                          const uint64_t *pages, const uint64_t *companion)
{
    using namespace GopMirror;
    if (surface && memory && rect && pages && companion)
        publish({surface, memory, nullptr, offset, stride, rect[0], rect[1], rect[2], rect[3], uncached,
                 {pages[0], pages[1], pages[2], pages[3]}, {companion[0], companion[1], companion[2]}, companion[3], {}});
    else if (copy && copy->getPhysicalAddress() == kSplash && stride == kPanelW * 4u)
        publish({nullptr, nullptr, copy, 0, stride, 0, 0, kPanelW, kPanelH, true, {}, {}, 0, {}});
    else publish({});
}

extern "C" void tb710fu_gop_mirror_power(int on)
{
    if (!on) GopMirror::publish({});
    if (tb710fu_dp_display_power) tb710fu_dp_display_power(on);
}

// Called only by the serialized OTG link worker. The first fetch is always
// initialized black. Neither direct-map slots nor the DSI scratch page move.
extern "C" uint32_t tb710fu_gop_mirror_prepare(uint32_t width, uint32_t height)
{
    using namespace GopMirror;
    if (!initialized() || !width || !height || width > 1920u || height > 1080u) return 0;
    IOLockLock(g.writer);
    IOLockLock(g.frames);
    const bool ready = g.panel && !g.sink && !tb710fu_backlight_is_off();
    IOLockUnlock(g.frames);
    if (ready && !g.buffers) {
        IOMemoryDescriptor *mem = IOMemoryDescriptor::withPhysicalAddress(
            kBase, 2u*kSlotBytes, kIODirectionInOut);
        if (mem) {
            g.buffers = mem->map(kIOMapAnywhere | kIOMapInhibitCache);
            mem->release();
        }
        if (g.buffers && (!g.buffers->getVirtualAddress() ||
            g.buffers->getPhysicalAddress() != kBase || g.buffers->getLength() != 2u*kSlotBytes))
            OSSafeReleaseNULL(g.buffers);
    }
    const bool ok = ready && g.buffers;
    if (ok) {
        g.width = width; g.height = height; g.back = 1u; g.retries = 0;
        bzero(reinterpret_cast<void *>(g.buffers->getVirtualAddress()), 2u*kSlotBytes);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    IOLockUnlock(g.writer);
    return ok ? kBase : 0;
}

extern "C" void tb710fu_gop_mirror_sink(GopMirror::Sink sink)
{
    using namespace GopMirror;
    if (!initialized()) return;
    IOLockLock(g.writer);
    IOLockLock(g.frames);
    g.sink = sink;
    if (++g.connection == 0) ++g.connection;
    g.used = 0;
    g.latest.write = {};
    __atomic_store_n(&tb710fu_gop_mirror_session, sink ? g.connection : 0, __ATOMIC_RELEASE);
    ++g.epoch;
    // A previous connection's companion may never have been copied back.
    // A newly latched pair must prove its own write. GOP and linear images
    // remain usable at attach, even when the desktop is completely still.
    if (sink && g.latest.companion[0]) g.waitingForFrame = true;
    if (sink && !g.waitingForFrame) thread_call_enter(g.work);
    IOLockUnlock(g.frames);
    if (!sink) {
        for (auto &v : g.views) {
            OSSafeReleaseNULL(v.view);
            OSSafeReleaseNULL(v.memory);
        }
    }
    IOLockUnlock(g.writer);
}
