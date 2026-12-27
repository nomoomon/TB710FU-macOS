#include "../CdcKernelTap.h"
#include "../CdcLogRing.h"

#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

static void check_bt(unsigned field, uint64_t value, const char *expected)
{
    uint8_t line[64];
    tb710fu_cdc_bt_value(field, value);
    const size_t n = strlen(expected);
    assert(tb710fu_cdc_log_tap_pending() == n);
    assert(tb710fu_cdc_log_tap_copy(line, sizeof(line)) == n);
    assert(memcmp(line, expected, n) == 0);
    assert(tb710fu_cdc_log_tap_consume(n));
}

int main(void)
{
    uint8_t bytes[8] = {0};

    assert(tb710fu_cdc_log_tap_pending() == 0);
    tb710fu_cdc_log_tap_putc('A');
    tb710fu_cdc_log_tap_putc('\r');
    tb710fu_cdc_log_tap_putc('\n');
    assert(tb710fu_cdc_log_tap_pending() == 2);
    assert(tb710fu_cdc_log_tap_copy(bytes, sizeof(bytes)) == 2);
    assert(bytes[0] == 'A' && bytes[1] == '\n');
    assert(tb710fu_cdc_log_tap_consume(2));
    assert(tb710fu_cdc_log_tap_pending() == 0);
    tb710fu_cdc_log_tap_append("ready\n", 6);
    assert(tb710fu_cdc_log_tap_copy(bytes, sizeof(bytes)) == 6);
    assert(bytes[0] == 'r' && bytes[5] == '\n');
    assert(tb710fu_cdc_log_tap_consume(6));
    assert(tb710fu_cdc_log_tap_pending() == 0);
    assert(tb710fu_cdc_log_tap_dropped() == 0);

    check_bt(0, 0, "\nTB710FU BT pc=0x0000000000000000\n");
    check_bt(1, UINT64_MAX, "\nTB710FU BT lr=0xffffffffffffffff\n");
    check_bt(2, 0xabc, "\nTB710FU BT esr=0x0000000000000abc\n");
    check_bt(3, UINT64_C(0x0123456789abcdef), "\nTB710FU BT caller=0x0123456789abcdef\n");
    check_bt(4, 1, "\nTB710FU BT slide=0x0000000000000001\n");
    check_bt(5, 16, "\nTB710FU BT count=0x0000000000000010\n");
    for (unsigned frame = 0; frame < 16; ++frame) {
        char expected[] = "\nTB710FU BT frame00=0x8000000000000001\n";
        expected[sizeof("\nTB710FU BT frame") - 1] = frame < 10 ? '0' : '1';
        expected[sizeof("\nTB710FU BT frame")] = "0123456789012345"[frame];
        check_bt(16 + frame, UINT64_C(0x8000000000000001), expected);
    }
    for (unsigned field = 6; field < 16; ++field) {
        tb710fu_cdc_bt_value(field, 1);
    }
    tb710fu_cdc_bt_value(32, 1);
    tb710fu_cdc_bt_value(~0u, 1);
    assert(tb710fu_cdc_log_tap_pending() == 0);
    assert(tb710fu_cdc_log_tap_dropped() == 0);

    /* Verify drop-oldest overwrite keeps the newest tail across wraparound. */
    uint8_t storage[8] = {0};
    struct tb710fu_cdc_log_ring ring;
    tb710fu_cdc_log_ring_init(&ring, storage, sizeof(storage));
    assert(tb710fu_cdc_log_ring_append_overwrite(&ring, (const uint8_t *)"123456", 6) == 6);
    assert(tb710fu_cdc_log_ring_append_overwrite(&ring, (const uint8_t *)"abcde", 5) == 5);
    assert(tb710fu_cdc_log_ring_pending(&ring) == 8);
    assert(tb710fu_cdc_log_ring_dropped(&ring) == 3);
    assert(tb710fu_cdc_log_ring_copy(&ring, bytes, sizeof(bytes)) == 8);
    assert(memcmp(bytes, "456abcde", 8) == 0);
    assert(tb710fu_cdc_log_ring_append_overwrite(&ring, (const uint8_t *)"0123456789AB", 12) == 8);
    assert(tb710fu_cdc_log_ring_pending(&ring) == 8);
    assert(tb710fu_cdc_log_ring_dropped(&ring) == 15);
    assert(tb710fu_cdc_log_ring_copy(&ring, bytes, sizeof(bytes)) == 8);
    assert(memcmp(bytes, "456789AB", 8) == 0);
    assert(tb710fu_cdc_log_ring_consume(&ring, 8));
    assert(tb710fu_cdc_log_ring_pending(&ring) == 0);
    ring.lock = 1;
    assert(tb710fu_cdc_log_ring_append_overwrite(&ring, bytes, sizeof(bytes)) == 0);
    ring.lock = 0;
    assert(tb710fu_cdc_log_ring_pending(&ring) == 0);
    assert(tb710fu_cdc_log_ring_dropped(&ring) == 15 + sizeof(bytes));
    return 0;
}
