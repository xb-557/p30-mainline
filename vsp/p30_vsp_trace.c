// SPDX-License-Identifier: GPL-2.0-only
// Optional trace for the pinned P5Y6 AVC build. Only read MMIO while the
// vendor poller has clocks enabled, before VSP_RELEASE_Dev resets the block.
#include <stdint.h>
#include <stdio.h>

typedef int (*poll_fn)(void *, uint32_t, uint32_t, uint32_t, uint32_t, const char *);
static poll_fn vendor_poll;

void set_vendor_poll(poll_fn fn)
{
	vendor_poll = fn;
}

int vsp_read_reg_poll(void *ctx, uint32_t reg, uint32_t mask, uint32_t value,
		      uint32_t count, const char *reason)
{
	if (!vendor_poll)
		return -1;
	int rc = vendor_poll(ctx, reg, mask, value, count, reason);
	if (!rc && reg != 0x6120801c)
		return rc;
	uintptr_t base = *(uintptr_t *)ctx + 0x61200000UL;
	// VAU geometry and error latches, AXIM, bitstream base and BSM status.
	static const uint16_t offsets[] = {
		0, 4, 0x10, 0x14, 0x18, 0x1c, 0x20,
		0x44, 0x48, 0x4c, 0x50, 0x54, 0x58, 0x5c, 0x60,
		0x101c, 0x1080, 0x8000, 0x8004, 0x8018, 0x801c,
	};
	fprintf(stderr, "VSP poll 0x%x rc=%d", reg, rc);
	for (size_t i = 0; i < sizeof(offsets) / sizeof(*offsets); i++) {
		uint32_t data = *(volatile uint32_t *)(base + offsets[i]);
		fprintf(stderr, " %04x=%08x", offsets[i], data);
	}
	fputc('\n', stderr);
	return rc;
}
