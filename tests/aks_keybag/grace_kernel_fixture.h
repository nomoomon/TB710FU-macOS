// Host-only continuous clock, one device-keybag timer and one notification worker.
#pragma once
#ifndef TB710FU_AKS_GRACE_HOST_TEST
#error "Only the AKS host integration test supplies this fixture"
#endif
#include <cassert>
#include <cstdint>

using thread_call_param_t = void *;
using thread_call_func_t = void (*)(void *, void *);
constexpr uint32_t THREAD_CALL_CONTINUOUS = 0x100;
namespace fixture {
struct GraceTimer {
    thread_call_func_t callback = nullptr;
    uint64_t deadline = 0;
    bool queued = false;
};
inline GraceTimer graceTimer, noticeWorker;
inline void drainNotices() {
    unsigned calls = 0;
    while (noticeWorker.queued) {
        assert(++calls <= 64);
        noticeWorker.queued = false;
        noticeWorker.callback(nullptr, nullptr);
    }
}
inline uint64_t nowNs;
inline void advanceGraceTo(uint64_t when) {
    nowNs = when;
    if (graceTimer.deadline && when >= graceTimer.deadline) {
        graceTimer.deadline = 0;
        graceTimer.callback(nullptr, nullptr);
    }
}
} // namespace fixture

using thread_call_t = fixture::GraceTimer *;
inline uint64_t mach_continuous_time() { return fixture::nowNs; }
inline void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns = t; }
inline void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *t) { *t = ns; }
inline thread_call_t thread_call_allocate(thread_call_func_t callback, void *) {
    // Keep the delayed timer and the immediate worker independent, whichever
    // is allocated first. Each is associated with its own callback.
    static fixture::GraceTimer calls[2];
    for (auto &call : calls) if (!call.callback || call.callback == callback) {
        call.callback = callback;
        return &call;
    }
    assert(false);
    return nullptr;
}
inline bool thread_call_enter(thread_call_t call) {
    const bool queued = fixture::noticeWorker.queued;
    fixture::noticeWorker.callback = call->callback;
    fixture::noticeWorker.queued = true;
    return queued;
}
inline bool thread_call_cancel(thread_call_t timer) {
    if (timer->callback == fixture::noticeWorker.callback) {
        const bool queued = fixture::noticeWorker.queued;
        fixture::noticeWorker.queued = false;
        return queued;
    }
    timer = &fixture::graceTimer;
    bool pending = timer->deadline != 0;
    timer->deadline = 0;
    return pending;
}
inline bool thread_call_enter_delayed_with_leeway(thread_call_t timer, void *, uint64_t deadline,
                                                  uint64_t leeway, uint32_t flags) {
    assert(flags == THREAD_CALL_CONTINUOUS && !leeway);
    fixture::graceTimer.callback = timer->callback;
    timer = &fixture::graceTimer;
    bool pending = timer->deadline != 0;
    timer->deadline = deadline;
    return pending;
}
