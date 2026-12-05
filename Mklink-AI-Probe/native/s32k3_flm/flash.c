/* MKLink CMSIS flash algorithm. Runs on the primary M7, entirely from SRAM.
 * Register definitions: NXP S32K3xx RM rev.11 ch.21/22 and S32K396 RM rev.4 ch.20/21.
 * Build one exact SKU and address interval per ELF. No persistent globals or absolute code pointers.
 */
#include <stdint.h>

#define REG(addr) (*(volatile uint32_t *)(uintptr_t)(addr))
#define SECTOR 8192u
#define DATA_BASE 0x10000000u
#define MCR_PGM 0x100u
#define MCR_ERS 0x10u
#define MCR_ESS 0x20u
#define MCR_EHV 1u
#define OWNER 0x00ff0000u
#define DONE 0x8000u
#define PEG 0x4000u
#define ERRORS 0x00030000u  /* PEP, PES (W1C) */
#define POLL_LIMIT 8000000u

/* CMSIS loaders expect a writable PrgData entry even for a stateless driver. */
__attribute__((used, section(".flm_rw"))) static uint32_t abi_padding;

struct flash_device {
    uint16_t version;
    char name[128];
    uint16_t type;
    uint32_t base, size, page, reserved;
    uint8_t erased;
    /* V4 firmware reads the complete CMSIS descriptor, including 16 sector
     * pairs. The terminator still immediately follows the one valid region. */
    uint32_t program_ms, erase_ms, sectors[16 * 2];
};
__attribute__((section("DevDscr"), used))
const struct flash_device FlashDevice = {
    0x101, DEVICE_NAME, 1, REGION_START, REGION_END - REGION_START, 1024, 0,
    0xff, 1000, 2000, {SECTOR, 0, UINT32_MAX, UINT32_MAX}
};

static int permitted(void) {
    /* MIDR1 and the two UTEST flag words are read only. A programmed flag
     * changes the memory map (FULL_MEM/AB_SWAP); this algorithm is for the factory map. */
    return (REG(0x40290004) >> 16) == ((0xbu << 10) | PART) &&
           !(REG(0xe000ed14) & (1u << 16)) && /* coherent debugger buffer and blank reads */
           REG(0x1b000000) == UINT32_MAX && REG(0x1b000004) == UINT32_MAX;
}
static int contains(uint32_t addr, uint32_t n) {
    return n && addr >= REGION_START && addr < REGION_END && n <= REGION_END - addr;
}
int Init(uint32_t addr, uint32_t clock, uint32_t fn) {
    (void)clock; (void)fn;
    return !contains(addr, 1) || !permitted();
}
int UnInit(uint32_t fn) { (void)fn; return 0; }

/* The V4 loader resolves a missing EraseChip to the start of PrgCode.
 * Give that call a real Thumb entry that always fails without touching MMIO. */
int EraseChip(void) { return 1; }

struct bank {
    uint32_t fmu, pfc, lock, mask;
};
static struct bank bank_for(uint32_t addr) {
    uint32_t fmu = 0x402ec000u, pfc = 0x40268000u;
    uint32_t block, offset, size;
    if (addr >= DATA_BASE) {
        size = DATA_SIZE;
        offset = addr - DATA_BASE;
        block = DATA_BLOCK;
    } else {
        uint32_t rel = addr - 0x00400000u;
#if PART == 389
        /* RM table 198 interleaves 1 MiB PFC1 and 2 MiB PFC0 banks. */
        if (rel < 0x200000u || (rel >= 0x600000u && rel < 0x800000u)) {
            /* The two PFC1 windows start at 0x00400000 and 0x00a00000. */
            size = 0x100000u;
            block = (rel < 0x200000u ? 0u : 2u) + ((rel & 0x100000u) != 0);
            fmu = 0x40580000u;
            pfc = 0x40068000u;
        } else {
            size = 0x200000u;
            block = rel < 0x600000u ? (rel - 0x200000u) / size : 2u + (rel - 0x800000u) / size;
        }
#else
        size = BLOCK_SIZE;
        block = rel / size;
#endif
        offset = rel & (size - 1u);
    }
    uint32_t singles = size > 0x40000u ? size - 0x40000u : 0;
    uint32_t lock, bit;
    if (offset < singles) {
        lock = 0x35cu;
        bit = offset >> 16;
    } else {
        lock = 0x340u;
        bit = (offset - singles) >> 13;
    }
    return (struct bank){fmu, pfc, pfc + lock + 4u * block, 1u << bit};
}

static uint32_t word(const uint8_t *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 |
           (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* One C40 main-interface transaction. Only the ordinary PFC sector lock is
 * temporarily changed. Hardware master ownership and access protection stay in force. */
static int transact_locked(uint32_t addr, const uint8_t *data, uint32_t length) {
    struct bank b = bank_for(addr);
    uint32_t cmd = data ? MCR_PGM : MCR_ERS;
    uint32_t mcr = REG(b.fmu), status = REG(b.fmu + 4);
    if ((mcr & (OWNER | MCR_PGM | MCR_ERS | MCR_ESS | MCR_EHV)) != OWNER ||
        !(status & DONE)) return 1;
    if (status & ERRORS) REG(b.fmu + 4) = status & ERRORS;
    uint32_t saved = REG(b.lock) & b.mask;
    if (saved) {
        REG(b.lock) &= ~b.mask;
        if (REG(b.lock) & b.mask) return 1;
    }
    int failed = 1;
    REG(b.pfc + 0x300u) = addr;
    uint32_t domain = REG(0x402780f4u) & 15u; /* XRDC.HWCFG1 MDID */
    if (REG(b.pfc + 0x300u) != addr || ((REG(b.fmu) & OWNER) >> 16) != domain) goto restore;
    if (data) {
        uint32_t first = (addr & 127u) / 4u;
        for (uint32_t i = 0; i < length; i += 4)
            REG(b.fmu + 0x100u + first * 4u + i) = word(data + i);
    } else {
        REG(b.fmu + 0x100u) = UINT32_MAX;
    }
    REG(b.fmu) |= cmd;
    if (!(REG(b.fmu) & cmd)) goto restore;
    REG(b.fmu) |= MCR_EHV;
    if (REG(b.fmu) & MCR_EHV) {
        uint32_t remaining = POLL_LIMIT;
        do { status = REG(b.fmu + 4); } while (!(status & DONE) && --remaining);
        failed = (status & (DONE | PEG | ERRORS)) != (DONE | PEG);
        REG(b.fmu) &= ~MCR_EHV;
        /* An abort has an asynchronous recovery interval. Never treat it as
         * an acknowledgement or repeat the command. */
        if (!(status & DONE)) {
            remaining = POLL_LIMIT;
            while (!(REG(b.fmu + 4) & DONE) && --remaining) {}
            if (!remaining) goto restore;
        }
    }
    REG(b.fmu) &= ~cmd;
restore:
    if (saved) {
        REG(b.lock) |= saved;
        if (!(REG(b.lock) & saved)) return 1;
    }
    return failed;
}

static int transact(uint32_t addr, const uint8_t *data, uint32_t length) {
    uint32_t mask;
    __asm volatile ("mrs %0, primask\n\tcpsid i" : "=r"(mask) :: "memory");
    int failed = transact_locked(addr, data, length);
    __asm volatile ("msr primask, %0" :: "r"(mask) : "memory");
    return failed;
}

int EraseSector(uint32_t addr) {
    if ((addr & (SECTOR - 1u)) || !contains(addr, SECTOR) || !permitted()) return 1;
    return transact(addr, 0, 0);
}
int ProgramPage(uint32_t addr, uint32_t n, const uint8_t *data) {
    if (!data || n > 1024u || ((addr | n) & 7u) || !contains(addr, n) || !permitted()) return 1;
    /* Reject a non-erased destination before issuing the first pulse of the page. */
    for (uint32_t i = 0; i < n; i += 4)
        if (REG(addr+i) != UINT32_MAX) return 1;
    while (n) {
        uint32_t size = 128u - (addr & 127u);
        if (size > n) size = n;
        /* Do not consume ECC on erased padding. A partial ECC doubleword or
         * a change to an already programmed unit must get a sector erase first. */
        uint32_t i = 0;
        while (i < size) {
            uint32_t start = i;
            while (i < size && (word(data+i) != UINT32_MAX || word(data+i+4) != UINT32_MAX))
                i += 8;
            if (i > start && transact(addr+start, data+start, i-start)) return 1;
            if (i < size) i += 8;
        }
        addr += size; data += size; n -= size;
    }
    return 0;
}
