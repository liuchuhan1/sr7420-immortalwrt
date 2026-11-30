// SPDX-License-Identifier: GPL-2.0-only
/*
 * SR7420 / ZX279133 stock Linux 5.4.196 CPU1 clean SRAM park module.
 *
 * Root cause proven from sr7420-uboot.bin:
 *   1. U-Boot leaves CPU1's VBAR_EL3 at DRAM 0x84000800 (never updated to SRAM
 *      0x00210800); any SMC on CPU1 traps into overwritten DRAM at 0x84000c00.
 *   2. SRAM PSCI_CPU_OFF (0x00211054) is an infinite WFI loop that never
 *      returns CPU1 to the SRAM EL1 spin loop at 0x00210fc8.
 *   3. SRAM PSCI_CPU_ON_64 (0x00211120) only writes entry to 0x00204000+cpu*8.
 *
 * When loaded on stock Linux 5.4.196 before CPU1 offline or kexec, this module
 * replaces psci_ops.cpu_off and psci_ops.affinity_info so CPU1 never executes
 * SMC, clears its SRAM mailbox 0x00204008, flushes its private L1 D-cache,
 * disables MMU/caches via stock __cpu_soft_restart, and parks in the OEM U-Boot
 * EL1 SRAM spin loop at 0x00210fc8.
 */

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef unsigned long size_t;

#define NULL ((void *)0)
#define ENODEV 19
#define EIO 5
#define ENOMEM 12

#define SRAM_MBOX_PHYS   0x00204000ULL
#define SRAM_MBOX_SIZE   0x1000UL
#define SRAM_PSCI_PHYS   0x00210000ULL
#define SRAM_PSCI_SIZE   0x2000UL
#define SRAM_SPIN_OFFSET 0x0fc8UL
#define SRAM_SPIN_PHYS   (SRAM_PSCI_PHYS + SRAM_SPIN_OFFSET)

/* Verified from stock-vmlinux-analysis.elf __ioremap callers */
#define PROT_DEVICE_NGNRE_GLOBAL 0x0068000000000707ULL
#define PROT_DEVICE_NGNRE_NG     0x0068000000000f07ULL

/* Verified from stock-vmlinux-analysis.elf psci_0_2_init @ 0xffffffc010af2560 */
struct psci_ops_54 {
	u32 (*get_version)(void);
	int (*cpu_suspend)(u32 state, unsigned long entry_point);
	int (*cpu_off)(u32 state);
	int (*cpu_on)(unsigned long cpuid, unsigned long entry_point);
	int (*migrate)(unsigned long cpuid);
	int (*affinity_info)(unsigned long target_affinity,
			     unsigned long lowest_affinity_level);
	int (*migrate_info_type)(void);
};

/* Exported symbols in stock Linux 5.4.196 (__ksymtab verified) */
extern int printk(const char *fmt, ...);
extern void *__ioremap(u64 phys_addr, size_t size, u64 prot);
extern void iounmap(volatile void *addr);
extern unsigned long kallsyms_lookup_name(const char *name);
extern void __udelay(unsigned long usecs);
extern int of_machine_is_compatible(const char *compat);

/* Exact 6 instructions at SRAM 0x00210fc8 verified in sr7420-uboot.bin */
static const u32 expected_sram_spin[6] = {
	0xd53800a0U, /* mrs   x0, mpidr_el1 */
	0xd37d1c00U, /* ubfiz x0, x0, #3, #8 */
	0x91481000U, /* add   x0, x0, #0x204, lsl #12 */
	0xf9400001U, /* ldr   x1, [x0] */
	0xb4ffffe1U, /* cbz   x1, #0x210fd4 */
	0xd61f0020U, /* br    x1 */
};

static struct psci_ops_54 *g_psci_ops;
static int (*g_orig_cpu_off)(u32 state);
static int (*g_orig_affinity_info)(unsigned long target, unsigned long lowest);

static volatile u8 *g_sram_mbox;
static volatile u8 *g_sram_psci;

static u64 g_pa_reserved_pg_dir;
static u64 g_pa_idmap_pg_dir;
static u64 g_pa_soft_restart;
static u64 g_idmap_t0sz;
static u64 g_init_mm_asid;

static volatile u32 g_park_seq __attribute__((aligned(64)));
static u32 g_acked_seq;

static inline u64 read_mpidr(void)
{
	u64 val;
	asm volatile("mrs %0, mpidr_el1" : "=r"(val));
	return val;
}

static inline void clean_inval_line(const volatile void *addr)
{
	asm volatile("dc civac, %0\n\tdsb sy" :: "r"(addr) : "memory");
}

static int sr7420_park_cpu_off(u32 state)
{
	u64 mpidr = read_mpidr();
	volatile u64 *mbox1;
	u64 pa_res, pa_idmap, pa_restart, t0sz, asid;

	if ((mpidr & 0xffULL) != 1ULL) {
		if (g_orig_cpu_off)
			return g_orig_cpu_off(state);
		return -ENODEV;
	}

	/* Snapshot all globals into local variables before cache/TTBR changes. */
	mbox1 = (volatile u64 *)(g_sram_mbox + 8);
	pa_res = g_pa_reserved_pg_dir;
	pa_idmap = g_pa_idmap_pg_dir;
	pa_restart = g_pa_soft_restart;
	t0sz = g_idmap_t0sz & 0x3fULL;
	asid = g_init_mm_asid;

	/* Mask interrupts, GICv3 Group1 CPU interface, and arch timers on CPU1. */
	asm volatile(
		"msr daifset, #0xf\n\t"
		"msr S3_0_C12_C12_7, xzr\n\t" /* icc_igrpen1_el1 = 0 */
		"msr cntv_ctl_el0, xzr\n\t"
		"msr cntp_ctl_el0, xzr\n\t"
		"isb\n\t"
		::: "memory"
	);

	/* Clear CPU1 SRAM mailbox 0x00204008 and read back to ensure completion. */
	*mbox1 = 0ULL;
	asm volatile("dsb sy" ::: "memory");
	while (*mbox1 != 0ULL) {
		*mbox1 = 0ULL;
		asm volatile("dsb sy" ::: "memory");
	}

	/* Notify CPU0's affinity_info hook that CPU1 is entering the final exit. */
	g_park_seq++;
	clean_inval_line(&g_park_seq);

	/*
	 * Pure register-only exit sequence (no stack/global memory accesses
	 * after L1 D-cache clean+invalidate):
	 *   1. Switch TTBR0 to reserved_pg_dir, flush local TLB.
	 *   2. Set TCR_EL1.T0SZ = idmap_t0sz.
	 *   3. Set TTBR1_EL1 ASID = init_mm ASID, install idmap_pg_dir in TTBR0.
	 *   4. Clean & invalidate CPU1 private L1 D-cache ONLY (Level 0) via
	 *      dc cisw, flush I-cache.
	 *   5. Branch to pa(__cpu_soft_restart)(0, 0x00210fc8, 0, 0, 0) which
	 *      clears SCTLR_EL1.{M,A,C,SA,I,IESB} and branches to 0x00210fc8.
	 */
	{
		register u64 r_res asm("x19") = pa_res;
		register u64 r_idmap asm("x20") = pa_idmap;
		register u64 r_restart asm("x21") = pa_restart;
		register u64 r_t0sz asm("x22") = t0sz;
		register u64 r_asid asm("x23") = asid;

		asm volatile(
			/* 1. Install reserved TTBR0 and invalidate local TLB */
			"msr ttbr0_el1, x19\n\t"
			"isb\n\t"
			"dsb nshst\n\t"
			"tlbi vmalle1\n\t"
			"dsb nsh\n\t"
			"isb\n\t"

			/* 2. Update TCR_EL1.T0SZ */
			"mrs x9, tcr_el1\n\t"
			"and x9, x9, #~0x3f\n\t"
			"orr x9, x9, x22\n\t"
			"msr tcr_el1, x9\n\t"
			"isb\n\t"

			/* 3. Install idmap_pg_dir into TTBR0_EL1 (matching cpu_do_switch_mm) */
			"mrs x9, ttbr1_el1\n\t"
			"bfi x9, x23, #48, #16\n\t"
			"msr ttbr1_el1, x9\n\t"
			"isb\n\t"
			"msr ttbr0_el1, x20\n\t"
			"isb\n\t"

			/* 4. Clean & invalidate private L1 D-cache ONLY (Level 0) */
			"msr csselr_el1, xzr\n\t"
			"isb\n\t"
			"mrs x9, ccsidr_el1\n\t"
			"and x10, x9, #7\n\t"
			"add x10, x10, #4\n\t"        /* line_shift */
			"ubfx x11, x9, #3, #10\n\t"   /* max_way */
			"ubfx x12, x9, #13, #15\n\t"  /* max_set */
			"clz w13, w11\n\t"            /* way_shift */
			"mov x14, x12\n\t"            /* set = max_set */
			"1:\n\t"
			"mov x15, x11\n\t"            /* way = max_way */
			"2:\n\t"
			"lsl x16, x15, x13\n\t"
			"lsl x17, x14, x10\n\t"
			"orr x16, x16, x17\n\t"
			"dc cisw, x16\n\t"
			"subs x15, x15, #1\n\t"
			"b.ge 2b\n\t"
			"subs x14, x14, #1\n\t"
			"b.ge 1b\n\t"
			"dsb sy\n\t"
			"ic iallu\n\t"
			"dsb sy\n\t"
			"isb\n\t"

			/* 5. Call pa(__cpu_soft_restart)(0, 0x00210fc8, 0, 0, 0) */
			"mov x0, xzr\n\t"
			"mov x1, #0x0fc8\n\t"
			"movk x1, #0x21, lsl #16\n\t"
			"mov x2, xzr\n\t"
			"mov x3, xzr\n\t"
			"mov x4, xzr\n\t"
			"br x21\n\t"
			:
			: "r"(r_res), "r"(r_idmap), "r"(r_restart), "r"(r_t0sz), "r"(r_asid)
			: "x0", "x1", "x2", "x3", "x4",
			  "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17",
			  "memory"
		);
	}

	for (;;)
		asm volatile("wfi");
	return 0;
}

static int sr7420_park_affinity_info(unsigned long target, unsigned long lowest)
{
	if ((target & 0xffUL) == 1UL && lowest == 0UL) {
		u32 seq = g_park_seq;
		asm volatile("dmb ishld" ::: "memory");
		if (seq != g_acked_seq) {
			/*
			 * Give CPU1 2 ms to finish its ~25-instruction exit
			 * into SRAM 0x00210fc8 before reporting OFF to CPU0.
			 */
			__udelay(2000);
			g_acked_seq = seq;
			return 1; /* PSCI_0_2_AFFINITY_LEVEL_OFF */
		}
		return 0; /* PSCI_0_2_AFFINITY_LEVEL_ON */
	}
	if (g_orig_affinity_info)
		return g_orig_affinity_info(target, lowest);
	return -1;
}

static int __attribute__((used)) sr7420_park_init(void)
{
	unsigned long sym_psci_ops, sym_cpu_off, sym_aff, sym_sec;
	unsigned long sym_restart, sym_idmap, sym_res, sym_t0sz;
	unsigned long sym_kimg_off, sym_init_mm, sym_ng;
	u64 kimage_voff, expected_pa_sec, mbox0, mbox1, rb, prot;
	int (*use_ng_fn)(void);
	int i;

	if (!of_machine_is_compatible("zte,133")) {
		printk("<3>sr7420_cpu1_park: incompatible board\n");
		return -ENODEV;
	}

	sym_psci_ops = kallsyms_lookup_name("psci_ops");
	sym_cpu_off  = kallsyms_lookup_name("psci_cpu_off");
	sym_aff      = kallsyms_lookup_name("psci_affinity_info");
	sym_sec      = kallsyms_lookup_name("secondary_entry");
	sym_restart  = kallsyms_lookup_name("__cpu_soft_restart");
	sym_idmap    = kallsyms_lookup_name("idmap_pg_dir");
	sym_res      = kallsyms_lookup_name("reserved_pg_dir");
	sym_t0sz     = kallsyms_lookup_name("idmap_t0sz");
	sym_kimg_off = kallsyms_lookup_name("kimage_voffset");
	sym_init_mm  = kallsyms_lookup_name("init_mm");
	sym_ng       = kallsyms_lookup_name("arm64_kernel_use_ng_mappings");

	if (!sym_psci_ops || !sym_cpu_off || !sym_aff || !sym_sec ||
	    !sym_restart || !sym_idmap || !sym_res || !sym_t0sz ||
	    !sym_kimg_off || !sym_init_mm) {
		printk("<3>sr7420_cpu1_park: missing required kernel symbols\n");
		return -ENODEV;
	}

	g_psci_ops = (struct psci_ops_54 *)sym_psci_ops;
	if ((unsigned long)g_psci_ops->cpu_off != sym_cpu_off ||
	    (unsigned long)g_psci_ops->affinity_info != sym_aff) {
		printk("<3>sr7420_cpu1_park: psci_ops mismatch cpu_off=0x%lx aff=0x%lx\n",
		       (unsigned long)g_psci_ops->cpu_off,
		       (unsigned long)g_psci_ops->affinity_info);
		return -ENODEV;
	}

	prot = PROT_DEVICE_NGNRE_GLOBAL;
	if (sym_ng) {
		use_ng_fn = (int (*)(void))sym_ng;
		if (use_ng_fn())
			prot = PROT_DEVICE_NGNRE_NG;
	}

	g_sram_mbox = (volatile u8 *)__ioremap(SRAM_MBOX_PHYS, SRAM_MBOX_SIZE, prot);
	if (!g_sram_mbox) {
		printk("<3>sr7420_cpu1_park: ioremap mbox failed\n");
		return -ENOMEM;
	}

	g_sram_psci = (volatile u8 *)__ioremap(SRAM_PSCI_PHYS, SRAM_PSCI_SIZE, prot);
	if (!g_sram_psci) {
		printk("<3>sr7420_cpu1_park: ioremap psci sram failed\n");
		iounmap(g_sram_mbox);
		g_sram_mbox = NULL;
		return -ENOMEM;
	}

	for (i = 0; i < 6; i++) {
		u32 insn = *(const volatile u32 *)(g_sram_psci + SRAM_SPIN_OFFSET + (i * 4));
		if (insn != expected_sram_spin[i]) {
			printk("<3>sr7420_cpu1_park: SRAM 0x%llx word[%d]=0x%08x expected=0x%08x\n",
			       SRAM_SPIN_PHYS + (u64)(i * 4), i, insn, expected_sram_spin[i]);
			goto err_unmap;
		}
	}

	kimage_voff = *(const u64 *)sym_kimg_off;
	expected_pa_sec = (u64)sym_sec - kimage_voff;
	mbox0 = *(const volatile u64 *)(g_sram_mbox + 0);
	mbox1 = *(const volatile u64 *)(g_sram_mbox + 8);

	printk("<6>sr7420_cpu1_park: SRAM verified spin=0x%llx mbox0=0x%llx mbox1=0x%llx expected_pa_sec=0x%llx\n",
	       SRAM_SPIN_PHYS, mbox0, mbox1, expected_pa_sec);

	if (mbox0 != SRAM_SPIN_PHYS || mbox1 != expected_pa_sec) {
		printk("<3>sr7420_cpu1_park: unexpected SRAM mailbox values\n");
		goto err_unmap;
	}

	/* Verify 0x00204008 is writable from Non-Secure EL1, then restore it. */
	*(volatile u64 *)(g_sram_mbox + 8) = 0ULL;
	asm volatile("dsb sy" ::: "memory");
	rb = *(const volatile u64 *)(g_sram_mbox + 8);
	*(volatile u64 *)(g_sram_mbox + 8) = mbox1;
	asm volatile("dsb sy" ::: "memory");
	if (rb != 0ULL || *(const volatile u64 *)(g_sram_mbox + 8) != mbox1) {
		printk("<3>sr7420_cpu1_park: SRAM mailbox write check failed rb=0x%llx\n", rb);
		goto err_unmap;
	}

	g_pa_reserved_pg_dir = (u64)sym_res - kimage_voff;
	g_pa_idmap_pg_dir = (u64)sym_idmap - kimage_voff;
	g_pa_soft_restart = (u64)sym_restart - kimage_voff;
	g_idmap_t0sz = *(const u64 *)sym_t0sz;
	g_init_mm_asid = *(const u64 *)((const u8 *)sym_init_mm + 0x2e0);
	g_park_seq = 0;
	g_acked_seq = 0;

	g_orig_cpu_off = g_psci_ops->cpu_off;
	g_orig_affinity_info = g_psci_ops->affinity_info;
	asm volatile("dsb ishst" ::: "memory");
	g_psci_ops->cpu_off = sr7420_park_cpu_off;
	g_psci_ops->affinity_info = sr7420_park_affinity_info;
	asm volatile("dsb sy" ::: "memory");

	printk("<6>sr7420_cpu1_park: armed (pa_restart=0x%llx pa_idmap=0x%llx t0sz=%llu)\n",
	       g_pa_soft_restart, g_pa_idmap_pg_dir, g_idmap_t0sz);
	return 0;

err_unmap:
	iounmap(g_sram_psci);
	iounmap(g_sram_mbox);
	g_sram_psci = NULL;
	g_sram_mbox = NULL;
	return -EIO;
}

static void __attribute__((used)) sr7420_park_exit(void)
{
	if (g_psci_ops) {
		if (g_psci_ops->cpu_off == sr7420_park_cpu_off)
			g_psci_ops->cpu_off = g_orig_cpu_off;
		if (g_psci_ops->affinity_info == sr7420_park_affinity_info)
			g_psci_ops->affinity_info = g_orig_affinity_info;
		asm volatile("dsb sy" ::: "memory");
	}
	if (g_sram_psci) {
		iounmap(g_sram_psci);
		g_sram_psci = NULL;
	}
	if (g_sram_mbox) {
		iounmap(g_sram_mbox);
		g_sram_mbox = NULL;
	}
	printk("<6>sr7420_cpu1_park: disarmed and restored original psci_ops\n");
}

/* Exact stock Linux 5.4.196 struct module layout verified from dcdp.ko & wltbl.ko */
struct sr7420_module_stub {
	u8 pad0[0x18];
	char name[56];
	u8 pad1[0x150 - 0x18 - 56];
	int (*init)(void);
	u8 pad2[0x2e0 - 0x158];
	void (*exit)(void);
	u8 pad3[0x300 - 0x2e8];
} __attribute__((aligned(64)));

_Static_assert(sizeof(struct sr7420_module_stub) == 0x300, "module size mismatch");
_Static_assert(__builtin_offsetof(struct sr7420_module_stub, name) == 0x18, "name offset");
_Static_assert(__builtin_offsetof(struct sr7420_module_stub, init) == 0x150, "init offset");
_Static_assert(__builtin_offsetof(struct sr7420_module_stub, exit) == 0x2e0, "exit offset");

struct sr7420_module_stub __this_module
	__attribute__((section(".gnu.linkonce.this_module"), used)) = {
	.name = "sr7420_cpu1_park",
	.init = sr7420_park_init,
	.exit = sr7420_park_exit,
};

static const char __modinfo_license[]
	__attribute__((section(".modinfo"), used, aligned(1))) = "license=GPL";
static const char __modinfo_desc[]
	__attribute__((section(".modinfo"), used, aligned(1))) = "description=SR7420 CPU1 clean SRAM park for kexec/hotplug";
static const char __modinfo_depends[]
	__attribute__((section(".modinfo"), used, aligned(1))) = "depends=";
static const char __modinfo_name[]
	__attribute__((section(".modinfo"), used, aligned(1))) = "name=sr7420_cpu1_park";
static const char __modinfo_vermagic[]
	__attribute__((section(".modinfo"), used, aligned(1))) = "vermagic=5.4.196 SMP mod_unload aarch64";
