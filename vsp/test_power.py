"""Run the patch's actual power-on helper against an in-memory regmap."""
from pathlib import Path
import os
import subprocess
import tempfile


HARNESS = r"""
#define BIT(n) (1u << (n))
#define SPRD_PMU_FORCE_SHUTDOWN_MASK (BIT(24) | BIT(25))
#define ETIMEDOUT 110
#define dev_err(...) ((void)0)
struct regmap { unsigned int cfg; };
struct sprd_pmu_domain_data { unsigned int pd_cfg_offs, status_offs, status_mask; };
struct sprd_pmu { struct regmap *base; };
struct sprd_pmu_domain { struct sprd_pmu_domain_data *data; struct sprd_pmu *pmu; };
static int scenario, samples, rounds, writes, restored, invalid;
static void usleep_range(int lo, int hi) {
    ++rounds;
    if (lo != 300 || hi < lo) invalid = 1;
}
static int regmap_read(struct regmap *map, int addr, unsigned int *v) {
    if (addr == 0x314) { *v = map->cfg; return 0; }
    if (addr != 0x514 || writes != 2) invalid = 1;
    ++samples;
    *v = BIT(31);  /* unrelated status must not delay the domain */
    if (scenario == 1 && samples == 2) *v |= BIT(19);
    if (scenario == 2) *v |= BIT(16);
    if (scenario == 3 && samples == 3) return -5;
    return 0;
}
static int regmap_clear_bits(struct regmap *map, int addr, unsigned int mask) {
    if (addr != 0x314 || mask != BIT(24 + writes)) invalid = 1;
    ++writes;
    if (scenario == 4 && writes == 2) return -5;
    map->cfg &= ~mask;
    return 0;
}
static int regmap_update_bits(struct regmap *map, int addr, unsigned int mask, unsigned int val) {
    if (addr != 0x314 || mask != SPRD_PMU_FORCE_SHUTDOWN_MASK) invalid = 1;
    ++restored;
    map->cfg = (map->cfg & ~mask) | (val & mask);
    return 0;
}
"""

TEST = r"""
int main(void) {
    struct sprd_pmu_domain_data data = {0x314, 0x514, 0x1f0000};
    struct regmap map;
    struct sprd_pmu pmu = {&map};
    struct sprd_pmu_domain pd = {&data, &pmu};
    for (scenario = 0; scenario < 5; ++scenario) {
        unsigned int initial = SPRD_PMU_FORCE_SHUTDOWN_MASK | 0xa5;
        samples = rounds = writes = restored = invalid = 0;
        map.cfg = initial;
        int ret = sprd_pmu_power_on_checked(&pd);
        if (invalid || writes != 2) return 10 + scenario;
        if (scenario < 2) {
            if (ret || restored || map.cfg != 0xa5) return 20 + scenario;
            if (samples != (scenario ? 5 : 3) || rounds != scenario + 1) return 30 + scenario;
        } else {
            if (restored != 1 || map.cfg != initial) return 40 + scenario;
            if (ret != (scenario == 2 ? -ETIMEDOUT : -5)) return 50 + scenario;
            if (scenario == 2 && rounds != 100) return 60;
        }
    }
    return 0;
}
"""


def main():
    patch = Path(__file__).with_name("0001-ums9230-describe-ap-vsp-domain.patch")
    added = "\n".join(s[1:] for s in patch.read_text().splitlines() if s.startswith("+"))
    start = added.index("static int sprd_pmu_power_on_checked(")
    helper = added[start:added.index("\n}", start) + 2]
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "test.exe"
        cmd = ["clang", "-Wall", "-Werror", "-x", "c", "-", "-o", str(exe)]
        if os.name == "nt":
            cmd += ["-fuse-ld=lld", "-nostdlib", "-Wl,/entry:main,/subsystem:console"]
        subprocess.run(cmd, input=HARNESS + helper + TEST, text=True, check=True, cwd=tmp)
        subprocess.run([str(exe)], check=True, timeout=5)
    print("VSP PM simulated regmap: clean, unstable, busy, read error, write error passed")


if __name__ == "__main__":
    main()
