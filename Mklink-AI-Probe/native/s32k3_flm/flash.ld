ENTRY(Init)
SECTIONS {
    . = 0;
    PrgCode : { *( .text .text.* .rodata .rodata.* ) . = ALIGN(8); }
    PrgData : { KEEP(*(.flm_rw)) }
    DevDscr : { KEEP(*(DevDscr)) }
    /DISCARD/ : { *(.ARM.exidx* .ARM.extab* .comment .note* .eh_frame*) }
}
