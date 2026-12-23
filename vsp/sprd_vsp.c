// SPDX-License-Identifier: GPL-2.0-only
/*
 * Unisoc UMS9230 (QogirL6 / SharkL5Pro) VSP IP20 hardware codec driver.
 *
 * Exposes /dev/sprd_vsp compatible with stock vpu.ko ioctl/mmap ABI while
 * using mainline AP_VSP genpd runtime PM, CCF clocks, APAHB reset syscon,
 * Linux DMA-BUF + sprd-iommu VAU mapping, and GIC SPI 34 interrupt handling.
 */

#include <linux/clk.h>
#include <linux/delay.h>
#include <linux/dma-buf.h>
#include <linux/dma-mapping.h>
#include <linux/fs.h>
#include <linux/interrupt.h>
#include <linux/io.h>
#include <linux/iommu.h>
#include <linux/list.h>
#include <linux/mfd/syscon.h>
#include <linux/miscdevice.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/of_device.h>
#include <linux/platform_device.h>
#include <linux/pm_runtime.h>
#include <linux/regmap.h>
#include <linux/scatterlist.h>
#include <linux/semaphore.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/wait.h>

extern int sprd_iommu_restore_device(struct device *dev);

#define SPRD_VPU_IOCTL_MAGIC		'm'
#define VPU_CONFIG_FREQ			_IOW(SPRD_VPU_IOCTL_MAGIC, 1, unsigned int)
#define VPU_GET_FREQ			_IOR(SPRD_VPU_IOCTL_MAGIC, 2, unsigned int)
#define VPU_ENABLE			_IO(SPRD_VPU_IOCTL_MAGIC, 3)
#define VPU_DISABLE			_IO(SPRD_VPU_IOCTL_MAGIC, 4)
#define VPU_ACQUAIRE			_IO(SPRD_VPU_IOCTL_MAGIC, 5)
#define VPU_RELEASE			_IO(SPRD_VPU_IOCTL_MAGIC, 6)
#define VPU_COMPLETE			_IO(SPRD_VPU_IOCTL_MAGIC, 7)
#define VPU_RESET			_IO(SPRD_VPU_IOCTL_MAGIC, 8)
#define VPU_HW_INFO			_IO(SPRD_VPU_IOCTL_MAGIC, 9)
#define VPU_VERSION			_IO(SPRD_VPU_IOCTL_MAGIC, 10)
#define VPU_GET_IOVA			_IOWR(SPRD_VPU_IOCTL_MAGIC, 11, struct vpu_iommu_map_data)
#define VPU_FREE_IOVA			_IOW(SPRD_VPU_IOCTL_MAGIC, 12, struct vpu_iommu_map_data)
#define VPU_GET_IOMMU_STATUS		_IO(SPRD_VPU_IOCTL_MAGIC, 13)
#define VPU_SET_CODEC_ID		_IOW(SPRD_VPU_IOCTL_MAGIC, 14, unsigned int)
#define VPU_GET_CODEC_COUNTER		_IOWR(SPRD_VPU_IOCTL_MAGIC, 15, unsigned int)
#define VPU_SET_SCENE			_IO(SPRD_VPU_IOCTL_MAGIC, 16)
#define VPU_GET_SCENE			_IO(SPRD_VPU_IOCTL_MAGIC, 17)
#define VPU_SYNC_GSP			_IO(SPRD_VPU_IOCTL_MAGIC, 18)

#define VSP_INT_REG_OFFSET		0x1000
#define VSP_INT_EN_OFF			0x0004
#define VSP_INT_CLR_OFF			0x0008
#define VSP_INT_STS_OFF			0x000c
#define VSP_MMAP_MAX_SIZE		0x14000

struct vpu_iommu_map_data {
	int fd;
	unsigned int pad;
	u64 size;
	u64 iova_addr;
	u8 need_cache_sync;
	u8 reserved[7];
};

struct sprd_vsp_buf_node {
	struct list_head list;
	struct file *owner;
	int fd;
	struct dma_buf *dmabuf;
	struct dma_buf_attachment *attach;
	struct sg_table *sgt;
	u64 iova_addr;
	u64 size;
};

struct sprd_vsp_dev {
	struct device *dev;
	struct miscdevice miscdev;
	phys_addr_t phys_base;
	resource_size_t phys_size;
	void __iomem *base;
	void __iomem *int_base;
	int irq;
	u32 ip_version;

	struct clk *clk_eb;
	struct clk *clk_vsp;
	struct clk *clk_parents[3]; /* 256M, 307.2M, 384M */
	u32 freq_level;

	struct regmap *reset_map;
	u32 reset_off;
	u32 reset_mask;

	struct regmap *domain_eb_map;
	u32 domain_eb_off;
	u32 domain_eb_mask;

	struct semaphore hw_sem;
	struct mutex map_lock;
	struct list_head map_list;

	wait_queue_head_t wait_done;
	int irq_done;
	u32 int_status;
	u32 scene_mode;
	atomic_t open_count;
	atomic_t irq_count;

	struct sprd_vsp_fh *active_fh;
};

struct sprd_vsp_fh {
	struct sprd_vsp_dev *vsp;
	bool acquired;
	bool enabled;
	u32 codec_id;
};

static void sprd_vsp_clr_int_mask(struct sprd_vsp_dev *vsp)
{
	/* Base + 0x14/0x18 are VAU default PPNs on IP20. */
	writel_relaxed(0, vsp->int_base + VSP_INT_EN_OFF);
	writel_relaxed(0x3ffff, vsp->int_base + VSP_INT_CLR_OFF);
}

static irqreturn_t sprd_vsp_isr(int irq, void *data)
{
	struct sprd_vsp_dev *vsp = data;
	u32 sts;

	if (!READ_ONCE(vsp->active_fh))
		return IRQ_NONE;

	sts = readl_relaxed(vsp->int_base + VSP_INT_STS_OFF);
	if (!(sts & 0x3ffff))
		return IRQ_NONE;

	if (sts & (BIT(0) | BIT(4) | BIT(5) | BIT(13) | BIT(14) | BIT(15)))
		dev_warn_ratelimited(vsp->dev, "VSP error irq sts=0x%08x\n", sts);

	sprd_vsp_clr_int_mask(vsp);
	vsp->int_status = sts;
	WRITE_ONCE(vsp->irq_done, 1);
	atomic_inc(&vsp->irq_count);
	wake_up_interruptible_all(&vsp->wait_done);
	return IRQ_HANDLED;
}

static int sprd_vsp_clk_enable(struct sprd_vsp_dev *vsp)
{
	struct clk *parent;
	int ret;

	ret = pm_runtime_resume_and_get(vsp->dev);
	if (ret < 0)
		return ret;

	ret = clk_prepare_enable(vsp->clk_eb);
	if (ret)
		goto err_pm;

	parent = vsp->clk_parents[min_t(u32, vsp->freq_level, 2)];
	ret = clk_set_parent(vsp->clk_vsp, parent);
	if (ret)
		goto err_eb;

	ret = clk_prepare_enable(vsp->clk_vsp);
	if (ret)
		goto err_eb;

	sprd_iommu_restore_device(vsp->dev);
	return 0;

err_eb:
	clk_disable_unprepare(vsp->clk_eb);
err_pm:
	pm_runtime_put_sync(vsp->dev);
	return ret;
}

static void sprd_vsp_clk_disable(struct sprd_vsp_dev *vsp)
{
	synchronize_irq(vsp->irq);
	sprd_vsp_clr_int_mask(vsp);
	clk_disable_unprepare(vsp->clk_vsp);
	clk_disable_unprepare(vsp->clk_eb);
	pm_runtime_put_sync(vsp->dev);
}

static int sprd_vsp_hw_reset(struct sprd_vsp_dev *vsp)
{
	int ret;

	if (!vsp->reset_map)
		return 0;

	ret = regmap_update_bits(vsp->reset_map, vsp->reset_off,
				 vsp->reset_mask, vsp->reset_mask);
	if (ret)
		return ret;
	udelay(10);
	ret = regmap_update_bits(vsp->reset_map, vsp->reset_off,
				 vsp->reset_mask, 0);
	if (ret)
		return ret;

	sprd_iommu_restore_device(vsp->dev);
	return 0;
}

static void sprd_vsp_unmap_node(struct sprd_vsp_dev *vsp,
				struct sprd_vsp_buf_node *node)
{
	bool pm_ok = pm_runtime_resume_and_get(vsp->dev) >= 0;
	bool clk_ok = pm_ok && !clk_prepare_enable(vsp->clk_eb);

	dma_buf_unmap_attachment_unlocked(node->attach, node->sgt,
					  DMA_BIDIRECTIONAL);
	dma_buf_detach(node->dmabuf, node->attach);
	dma_buf_put(node->dmabuf);
	kfree(node);

	if (clk_ok)
		clk_disable_unprepare(vsp->clk_eb);
	if (pm_ok)
		pm_runtime_put_sync(vsp->dev);
}

static int sprd_vsp_get_iova(struct sprd_vsp_dev *vsp, struct file *filp,
			     struct vpu_iommu_map_data *data)
{
	struct sprd_vsp_buf_node *node;
	struct dma_buf *dmabuf;
	struct dma_buf_attachment *attach;
	struct sg_table *sgt;
	dma_addr_t iova;
	struct scatterlist *sg;
	size_t mapped = 0;
	unsigned int i;
	int ret;

	if (data->fd < 0)
		return -EINVAL;

	ret = pm_runtime_resume_and_get(vsp->dev);
	if (ret < 0)
		return ret;

	ret = clk_prepare_enable(vsp->clk_eb);
	if (ret) {
		pm_runtime_put_sync(vsp->dev);
		return ret;
	}

	dmabuf = dma_buf_get(data->fd);
	if (IS_ERR(dmabuf)) {
		ret = PTR_ERR(dmabuf);
		goto err_clk;
	}

	attach = dma_buf_attach(dmabuf, vsp->dev);
	if (IS_ERR(attach)) {
		ret = PTR_ERR(attach);
		goto err_put;
	}

	sgt = dma_buf_map_attachment_unlocked(attach, DMA_BIDIRECTIONAL);
	if (IS_ERR(sgt)) {
		ret = PTR_ERR(sgt);
		goto err_detach;
	}

	/* The codec ABI has one base address and no scatterlist. The P30
	 * VAU aperture is [0x20000000, 0x30000000). Reject holes and short
	 * mappings before publishing any address to the decoder.
	 */
	ret = -ERANGE;
	if (!sgt->nents || !dmabuf->size)
		goto err_unmap;
	iova = sg_dma_address(sgt->sgl);
	if (iova < 0x20000000 || iova >= 0x30000000 ||
	    dmabuf->size > 0x30000000 - iova)
		goto err_unmap;
	for_each_sgtable_dma_sg(sgt, sg, i) {
		if (!sg_dma_len(sg) || sg_dma_address(sg) != iova + mapped ||
		    sg_dma_len(sg) > 0x30000000 - iova - mapped)
			goto err_unmap;
		mapped += sg_dma_len(sg);
	}
	if (mapped < dmabuf->size)
		goto err_unmap;

	node = kzalloc(sizeof(*node), GFP_KERNEL);
	if (!node) {
		ret = -ENOMEM;
		goto err_unmap;
	}

	node->owner = filp;
	node->fd = data->fd;
	node->dmabuf = dmabuf;
	node->attach = attach;
	node->sgt = sgt;
	node->iova_addr = iova;
	node->size = dmabuf->size;

	mutex_lock(&vsp->map_lock);
	list_add(&node->list, &vsp->map_list);
	mutex_unlock(&vsp->map_lock);

	data->iova_addr = node->iova_addr;
	data->size = node->size;
	clk_disable_unprepare(vsp->clk_eb);
	pm_runtime_put_sync(vsp->dev);
	return 0;

err_unmap:
	dma_buf_unmap_attachment_unlocked(attach, sgt, DMA_BIDIRECTIONAL);
err_detach:
	dma_buf_detach(dmabuf, attach);
err_put:
	dma_buf_put(dmabuf);
err_clk:
	clk_disable_unprepare(vsp->clk_eb);
	pm_runtime_put_sync(vsp->dev);
	return ret;
}

static int sprd_vsp_free_iova(struct sprd_vsp_dev *vsp, struct file *filp,
			      struct vpu_iommu_map_data *data)
{
	struct sprd_vsp_buf_node *node, *tmp, *found = NULL;

	mutex_lock(&vsp->map_lock);
	list_for_each_entry_safe(node, tmp, &vsp->map_list, list) {
		if (node->owner == filp &&
		    node->iova_addr == data->iova_addr &&
		    node->size == data->size) {
			list_del(&node->list);
			found = node;
			break;
		}
	}
	mutex_unlock(&vsp->map_lock);

	if (!found)
		return -ENOENT;

	sprd_vsp_unmap_node(vsp, found);
	return 0;
}

static long sprd_vsp_ioctl(struct file *filp, unsigned int cmd,
			   unsigned long arg)
{
	struct sprd_vsp_fh *fh = filp->private_data;
	struct sprd_vsp_dev *vsp = fh->vsp;
	struct vpu_iommu_map_data map_data;
	u32 val;
	long rem;
	int ret = 0;

	switch (cmd) {
	case VPU_CONFIG_FREQ:
		if (get_user(val, (u32 __user *)arg))
			return -EFAULT;
		/* Stock freq indices: 0/1=256M, 2=307.2M, 3+=384M */
		val = (val >= 3) ? 2 : (val == 2 ? 1 : 0);
		if (fh->enabled) {
			ret = clk_set_parent(vsp->clk_vsp, vsp->clk_parents[val]);
			if (ret)
				return ret;
		}
		vsp->freq_level = val;
		return 0;

	case VPU_GET_FREQ:
		val = clk_get_rate(vsp->clk_vsp);
		return put_user(val, (u32 __user *)arg);

	case VPU_ENABLE:
		if (fh->enabled)
			return 0;
		ret = sprd_vsp_clk_enable(vsp);
		if (!ret) {
			fh->enabled = true;
			WRITE_ONCE(vsp->active_fh, fh);
		}
		return ret;

	case VPU_DISABLE:
		if (!fh->enabled)
			return 0;
		fh->enabled = false;
		if (vsp->active_fh == fh)
			WRITE_ONCE(vsp->active_fh, NULL);
		sprd_vsp_clk_disable(vsp);
		return 0;

	case VPU_ACQUAIRE:
		if (fh->acquired)
			return 0;
		ret = down_timeout(&vsp->hw_sem, msecs_to_jiffies(1000));
		if (ret)
			return -ETIMEDOUT;
		fh->acquired = true;
		vsp->irq_done = 0;
		return 0;

	case VPU_RELEASE:
		if (!fh->acquired)
			return 0;
		fh->acquired = false;
		up(&vsp->hw_sem);
		return 0;

	case VPU_COMPLETE:
		if (!fh->enabled)
			return -EINVAL;
		rem = wait_event_interruptible_timeout(vsp->wait_done,
						       READ_ONCE(vsp->irq_done) != 0,
						       msecs_to_jiffies(1000));
		if (rem < 0)
			return rem;
		if (rem == 0) {
			sprd_vsp_clr_int_mask(vsp);
			WRITE_ONCE(vsp->irq_done, 0);
			return -ETIMEDOUT;
		}
		val = vsp->int_status & ~BIT(30);
		WRITE_ONCE(vsp->irq_done, 0);
		return put_user(val, (u32 __user *)arg);

	case VPU_RESET:
		if (!fh->enabled)
			return -EINVAL;
		vsp->irq_done = 0;
		return sprd_vsp_hw_reset(vsp);

	case VPU_HW_INFO:
		val = 0;
		if (vsp->domain_eb_map)
			regmap_read(vsp->domain_eb_map, vsp->domain_eb_off, &val);
		return put_user(val, (u32 __user *)arg);

	case VPU_VERSION:
		return put_user(vsp->ip_version, (u32 __user *)arg);

	case VPU_GET_IOVA:
		if (copy_from_user(&map_data, (void __user *)arg, sizeof(map_data)))
			return -EFAULT;
		ret = sprd_vsp_get_iova(vsp, filp, &map_data);
		if (ret)
			return ret;
		if (copy_to_user((void __user *)arg, &map_data, sizeof(map_data)))
			return -EFAULT;
		return 0;

	case VPU_FREE_IOVA:
		if (copy_from_user(&map_data, (void __user *)arg, sizeof(map_data)))
			return -EFAULT;
		return sprd_vsp_free_iova(vsp, filp, &map_data);

	case VPU_GET_IOMMU_STATUS:
		return iommu_get_domain_for_dev(vsp->dev) ? 0 : -ENODEV;

	case VPU_SET_CODEC_ID:
		if (get_user(fh->codec_id, (u32 __user *)arg))
			return -EFAULT;
		return 0;

	case VPU_GET_CODEC_COUNTER:
		val = atomic_read(&vsp->open_count);
		return put_user(val, (u32 __user *)arg);

	case VPU_SET_SCENE:
		if (get_user(vsp->scene_mode, (u32 __user *)arg))
			return -EFAULT;
		return 0;

	case VPU_GET_SCENE:
		return put_user(vsp->scene_mode, (u32 __user *)arg);

	case VPU_SYNC_GSP:
		return 0;

	default:
		return -ENOTTY;
	}
}

static int sprd_vsp_mmap(struct file *filp, struct vm_area_struct *vma)
{
	struct sprd_vsp_fh *fh = filp->private_data;
	struct sprd_vsp_dev *vsp = fh->vsp;
	unsigned long size = vma->vm_end - vma->vm_start;

	if (size == 0 || size > VSP_MMAP_MAX_SIZE || size > vsp->phys_size)
		return -EINVAL;

	vma->vm_page_prot = pgprot_noncached(vma->vm_page_prot);
	return remap_pfn_range(vma, vma->vm_start,
			       vsp->phys_base >> PAGE_SHIFT,
			       size, vma->vm_page_prot);
}

static int sprd_vsp_open(struct inode *inode, struct file *filp)
{
	struct miscdevice *mdev = filp->private_data;
	struct sprd_vsp_dev *vsp = container_of(mdev, struct sprd_vsp_dev, miscdev);
	struct sprd_vsp_fh *fh;

	fh = kzalloc(sizeof(*fh), GFP_KERNEL);
	if (!fh)
		return -ENOMEM;

	fh->vsp = vsp;
	filp->private_data = fh;
	atomic_inc(&vsp->open_count);
	return 0;
}

static int sprd_vsp_release(struct inode *inode, struct file *filp)
{
	struct sprd_vsp_fh *fh = filp->private_data;
	struct sprd_vsp_dev *vsp = fh->vsp;
	struct sprd_vsp_buf_node *node, *tmp;
	LIST_HEAD(to_free);

	mutex_lock(&vsp->map_lock);
	list_for_each_entry_safe(node, tmp, &vsp->map_list, list) {
		if (node->owner == filp)
			list_move(&node->list, &to_free);
	}
	mutex_unlock(&vsp->map_lock);

	list_for_each_entry_safe(node, tmp, &to_free, list) {
		list_del(&node->list);
		sprd_vsp_unmap_node(vsp, node);
	}

	if (fh->enabled) {
		if (fh->acquired) {
			/* Process exited while owning VSP hardware: reset before release. */
			sprd_vsp_clr_int_mask(vsp);
			sprd_vsp_hw_reset(vsp);
		}
		WRITE_ONCE(vsp->irq_done, 0);
		vsp->int_status = 0;
		fh->enabled = false;
		if (vsp->active_fh == fh)
			WRITE_ONCE(vsp->active_fh, NULL);
		sprd_vsp_clk_disable(vsp);
	}
	if (fh->acquired) {
		WRITE_ONCE(vsp->irq_done, 0);
		fh->acquired = false;
		up(&vsp->hw_sem);
	}
	atomic_dec(&vsp->open_count);
	kfree(fh);
	return 0;
}

static const struct file_operations sprd_vsp_fops = {
	.owner		= THIS_MODULE,
	.open		= sprd_vsp_open,
	.release	= sprd_vsp_release,
	.unlocked_ioctl	= sprd_vsp_ioctl,
	.compat_ioctl	= sprd_vsp_ioctl,
	.mmap		= sprd_vsp_mmap,
};

static ssize_t irq_count_show(struct device *dev,
			      struct device_attribute *attr, char *buf)
{
	struct sprd_vsp_dev *vsp = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%d\n", atomic_read(&vsp->irq_count));
}
static DEVICE_ATTR_RO(irq_count);

static int sprd_vsp_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct sprd_vsp_dev *vsp;
	struct resource *res;
	u32 args[2];
	int ret;

	vsp = devm_kzalloc(dev, sizeof(*vsp), GFP_KERNEL);
	if (!vsp)
		return -ENOMEM;

	vsp->dev = dev;
	platform_set_drvdata(pdev, vsp);

	res = platform_get_resource(pdev, IORESOURCE_MEM, 0);
	if (!res)
		return -EINVAL;
	vsp->phys_base = res->start;
	vsp->phys_size = resource_size(res);

	/*
	 * VAU IOMMU owns the first 0x80 bytes at 0x32000000 via
	 * devm_platform_ioremap_resource(). Map VSP non-exclusively so both
	 * drivers coexist without resource conflict.
	 */
	vsp->base = devm_ioremap(dev, res->start, resource_size(res));
	if (!vsp->base)
		return -ENOMEM;
	vsp->int_base = vsp->base + VSP_INT_REG_OFFSET;

	vsp->irq = platform_get_irq(pdev, 0);
	if (vsp->irq < 0)
		return vsp->irq;

	if (of_property_read_u32(dev->of_node, "sprd,video_ip_version",
				 &vsp->ip_version))
		vsp->ip_version = 20;

	vsp->clk_eb = devm_clk_get(dev, "clk_ahb_gate_vsp_eb");
	if (IS_ERR(vsp->clk_eb))
		return dev_err_probe(dev, PTR_ERR(vsp->clk_eb), "missing clk_ahb_gate_vsp_eb\n");

	vsp->clk_vsp = devm_clk_get(dev, "clk_vsp");
	if (IS_ERR(vsp->clk_vsp))
		return dev_err_probe(dev, PTR_ERR(vsp->clk_vsp), "missing clk_vsp\n");

	vsp->clk_parents[0] = devm_clk_get(dev, "clk_src_256m");
	vsp->clk_parents[1] = devm_clk_get(dev, "clk_src_307m2");
	vsp->clk_parents[2] = devm_clk_get(dev, "clk_src_384m");
	for (int i = 0; i < ARRAY_SIZE(vsp->clk_parents); i++)
		if (IS_ERR(vsp->clk_parents[i]))
			return dev_err_probe(dev, PTR_ERR(vsp->clk_parents[i]),
					     "missing VSP parent %d\n", i);
	vsp->freq_level = 2; /* default 384 MHz */

	vsp->reset_map = syscon_regmap_lookup_by_phandle_args(dev->of_node,
							      "reset-syscon",
							      2, args);
	if (IS_ERR(vsp->reset_map)) {
		dev_warn(dev, "no reset-syscon (%ld)\n", PTR_ERR(vsp->reset_map));
		vsp->reset_map = NULL;
	} else {
		vsp->reset_off = args[0];
		vsp->reset_mask = args[1];
	}

	vsp->domain_eb_map = syscon_regmap_lookup_by_phandle_args(dev->of_node,
								  "vsp-domain-eb-syscon",
								  2, args);
	if (IS_ERR(vsp->domain_eb_map)) {
		vsp->domain_eb_map = NULL;
	} else {
		vsp->domain_eb_off = args[0];
		vsp->domain_eb_mask = args[1];
	}

	dma_set_mask_and_coherent(dev, DMA_BIT_MASK(32));

	sema_init(&vsp->hw_sem, 1);
	mutex_init(&vsp->map_lock);
	INIT_LIST_HEAD(&vsp->map_list);
	init_waitqueue_head(&vsp->wait_done);

	ret = devm_request_irq(dev, vsp->irq, sprd_vsp_isr, IRQF_SHARED,
			       "sprd-vsp", vsp);
	if (ret)
		return dev_err_probe(dev, ret, "failed to request VSP IRQ\n");

	vsp->miscdev.minor = MISC_DYNAMIC_MINOR;
	vsp->miscdev.name = "sprd_vsp";
	vsp->miscdev.fops = &sprd_vsp_fops;
	vsp->miscdev.parent = dev;

	ret = misc_register(&vsp->miscdev);
	if (ret)
		return ret;

	device_create_file(dev, &dev_attr_irq_count);
	pm_runtime_enable(dev);

	dev_info(dev, "Unisoc VSP IP%u ready (/dev/sprd_vsp, irq=%d, iommu=%s)\n",
		 vsp->ip_version, vsp->irq,
		 iommu_get_domain_for_dev(dev) ? "attached" : "none");
	return 0;
}

static void sprd_vsp_remove(struct platform_device *pdev)
{
	struct sprd_vsp_dev *vsp = platform_get_drvdata(pdev);

	pm_runtime_disable(&pdev->dev);
	device_remove_file(&pdev->dev, &dev_attr_irq_count);
	misc_deregister(&vsp->miscdev);
}

static const struct of_device_id sprd_vsp_of_match[] = {
	{ .compatible = "sprd,qogirl6-vsp" },
	{ .compatible = "sprd,sharkl5pro-vsp" },
	{ }
};
MODULE_DEVICE_TABLE(of, sprd_vsp_of_match);

static struct platform_driver sprd_vsp_driver = {
	.probe		= sprd_vsp_probe,
	.remove		= sprd_vsp_remove,
	.driver		= {
		.name		= "sprd-vsp",
		.of_match_table	= sprd_vsp_of_match,
	},
};
module_platform_driver(sprd_vsp_driver);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Unisoc UMS9230 VSP IP20 hardware video codec driver");
