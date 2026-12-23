// SPDX-License-Identifier: GPL-2.0-only
// Minimal glibc bridge for the P5Y6 decoders prepared by prepare_decoder.py.
// cc -O2 -fPIC -shared -Wl,-z,defs,-soname,libp30.so -o libp30.so p30_codec_compat.c
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-heap.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

int *__errno(void)
{
	return &errno;
}

int property_get(const char *name, char *out, const char *fallback)
{
	(void)name;
	// Android PROPERTY_VALUE_MAX includes the terminator.
	size_t n = fallback ? strnlen(fallback, 91) : 0;
	if (n)
		memmove(out, fallback, n);
	out[n] = 0;
	return n;
}

int __android_log_vprint(int priority, const char *tag, const char *fmt, va_list ap)
{
	if (priority < 5)
		return 0;
	fprintf(stderr, "%s: ", tag ? tag : "vsp");
	int result = vfprintf(stderr, fmt, ap);
	fputc('\n', stderr);
	return result;
}

int __android_log_print(int priority, const char *tag, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	int result = __android_log_vprint(priority, tag, fmt, ap);
	va_end(ap);
	return result;
}

// VP9 uses the C libdmabufheap API. A handle carries no per-client state.
static char allocator;

void *CreateDmabufHeapBufferAllocator(void)
{
	return &allocator;
}

void FreeDmabufHeapBufferAllocator(void *handle)
{
	(void)handle;
}

int DmabufHeapAlloc(void *handle, const char *heap, size_t len,
		    unsigned int flags, size_t alignment)
{
	struct dma_heap_allocation_data alloc = {
		.len = len,
		.fd_flags = O_RDWR | O_CLOEXEC,
	};
	if (handle != &allocator || !heap || !len || flags || alignment)
		return -EINVAL;
	// Cached memory cannot silently replace uncached without sync support.
	if (strcmp(heap, "system-uncached") != 0)
		return -ENOTSUP;
	int fd = open("/dev/dma_heap/system-uncached", O_RDWR | O_CLOEXEC);
	if (fd < 0)
		return -errno;
	int result = ioctl(fd, DMA_HEAP_IOCTL_ALLOC, &alloc) < 0 ?
		     -errno : (int)alloc.fd;
	close(fd);
	return result;
}
