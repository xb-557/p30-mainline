// SPDX-License-Identifier: GPL-2.0-only
/*
 * Native Linux hardware verification tool for Unisoc UMS9230 /dev/sprd_vsp.
 * Verifies AP_VSP power domain, clocks, APAHB reset, VAU IOMMU DMA-BUF IOVA
 * mapping (0x20000000..0x2fffffff), and non-cached MMIO register access.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>
#include <linux/dma-heap.h>

#define SPRD_VPU_IOCTL_MAGIC	'm'
#define VPU_CONFIG_FREQ		_IOW(SPRD_VPU_IOCTL_MAGIC, 1, unsigned int)
#define VPU_GET_FREQ		_IOR(SPRD_VPU_IOCTL_MAGIC, 2, unsigned int)
#define VPU_ENABLE		_IO(SPRD_VPU_IOCTL_MAGIC, 3)
#define VPU_DISABLE		_IO(SPRD_VPU_IOCTL_MAGIC, 4)
#define VPU_ACQUAIRE		_IO(SPRD_VPU_IOCTL_MAGIC, 5)
#define VPU_RELEASE		_IO(SPRD_VPU_IOCTL_MAGIC, 6)
#define VPU_COMPLETE		_IO(SPRD_VPU_IOCTL_MAGIC, 7)
#define VPU_RESET		_IO(SPRD_VPU_IOCTL_MAGIC, 8)
#define VPU_HW_INFO		_IO(SPRD_VPU_IOCTL_MAGIC, 9)
#define VPU_VERSION		_IO(SPRD_VPU_IOCTL_MAGIC, 10)
#define VPU_GET_IOVA		_IOWR(SPRD_VPU_IOCTL_MAGIC, 11, struct vpu_iommu_map_data)
#define VPU_FREE_IOVA		_IOW(SPRD_VPU_IOCTL_MAGIC, 12, struct vpu_iommu_map_data)
#define VPU_GET_IOMMU_STATUS	_IO(SPRD_VPU_IOCTL_MAGIC, 13)

struct vpu_iommu_map_data {
	int32_t fd;
	uint32_t pad;
	uint64_t size;
	uint64_t iova_addr;
	uint8_t need_cache_sync;
	uint8_t reserved[7];
};

static int alloc_dmabuf(size_t size)
{
	const char *heaps[] = {
		"/dev/dma_heap/linux,cma",
		"/dev/dma_heap/system",
	};
	for (size_t i = 0; i < 2; i++) {
		int hfd = open(heaps[i], O_RDWR);
		if (hfd < 0)
			continue;
		struct dma_heap_allocation_data alloc = {
			.len = size,
			.fd_flags = O_RDWR | O_CLOEXEC,
		};
		if (ioctl(hfd, DMA_HEAP_IOCTL_ALLOC, &alloc) == 0) {
			printf("DMA_HEAP=%s fd=%d len=%zu\n", heaps[i], (int)alloc.fd, size);
			close(hfd);
			return alloc.fd;
		}
		close(hfd);
	}
	return -1;
}

int main(void)
{
	int fd = open("/dev/sprd_vsp", O_RDWR);
	if (fd < 0) {
		perror("open /dev/sprd_vsp");
		return 1;
	}

	uint32_t ver = 0, hw_info = 0, freq = 0;
	if (ioctl(fd, VPU_VERSION, &ver) < 0) {
		perror("VPU_VERSION");
		return 1;
	}
	if (ioctl(fd, VPU_HW_INFO, &hw_info) < 0) {
		perror("VPU_HW_INFO");
		return 1;
	}
	int mmu_st = ioctl(fd, VPU_GET_IOMMU_STATUS, 0);
	printf("VPU_VERSION=%u VPU_HW_INFO=0x%08x IOMMU_STATUS=%d\n", ver, hw_info, mmu_st);

	if (ioctl(fd, VPU_ACQUAIRE, 0) < 0) {
		perror("VPU_ACQUAIRE");
		return 1;
	}
	if (ioctl(fd, VPU_ENABLE, 0) < 0) {
		perror("VPU_ENABLE");
		return 1;
	}

	const uint32_t rates[] = { 256000000, 307200000, 384000000 };
	int failed = 0;
	for (uint32_t lvl = 1; lvl <= 3; lvl++) {
		if (ioctl(fd, VPU_CONFIG_FREQ, &lvl) < 0 ||
		    ioctl(fd, VPU_GET_FREQ, &freq) < 0) {
			perror("VPU_FREQ");
			return 1;
		}
		printf("FREQ level=%u -> %u Hz\n", lvl, freq);
		if (freq != rates[lvl - 1]) {
			fprintf(stderr, "Expected %u Hz\n", rates[lvl - 1]);
			failed = 1;
		}
	}

	if (ioctl(fd, VPU_RESET, 0) < 0) {
		perror("VPU_RESET");
		return 1;
	}

	volatile uint32_t *mmio = mmap(NULL, 0xc000, PROT_READ | PROT_WRITE,
				       MAP_SHARED, fd, 0);
	if (mmio == MAP_FAILED) {
		perror("mmap /dev/sprd_vsp");
		return 1;
	}
	printf("MMIO VAU_VER=0x%08x VAU_CFG=0x%08x VAU_FIRST_PPN=0x%08x VAU_FIRST_VPN=0x%08x\n",
	       mmio[0x00 / 4], mmio[0x04 / 4], mmio[0x10 / 4], mmio[0x1c / 4]);
	printf("MMIO VSP_GLB_0x00=0x%08x INT_EN=0x%08x INT_STS=0x%08x VSP_0x1000=0x%08x\n",
	       mmio[0x1000 / 4], mmio[0x1004 / 4], mmio[0x100c / 4], mmio[0x2000 / 4]);
	munmap((void *)mmio, 0xc000);

	int dmabuf_fd = alloc_dmabuf(65536);
	if (dmabuf_fd >= 0) {
		struct vpu_iommu_map_data md;
		memset(&md, 0, sizeof(md));
		md.fd = dmabuf_fd;
		if (ioctl(fd, VPU_GET_IOVA, &md) < 0) {
			perror("VPU_GET_IOVA");
			close(dmabuf_fd);
			return 1;
		}
		printf("IOVA_MAP ok: iova=0x%08llx size=%llu\n",
		       (unsigned long long)md.iova_addr, (unsigned long long)md.size);
		if (md.size != 65536 || md.iova_addr < 0x20000000 ||
		    md.iova_addr > 0x30000000 - 65536) {
			fprintf(stderr, "Unexpected IOVA range\n");
			failed = 1;
		}
		if (ioctl(fd, VPU_FREE_IOVA, &md) < 0) {
			perror("VPU_FREE_IOVA");
			close(dmabuf_fd);
			return 1;
		}
		printf("IOVA_UNMAP ok\n");
		close(dmabuf_fd);
	} else {
		printf("DMA_HEAP unavailable\n");
		failed = 1;
	}

	ioctl(fd, VPU_DISABLE, 0);
	ioctl(fd, VPU_RELEASE, 0);
	close(fd);
	if (failed)
		return 1;
	printf("P30_VSP_HW_TEST_PASS\n");
	return 0;
}
