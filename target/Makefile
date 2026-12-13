# Cross-build the on-target programs for QNX 8.0 with the SDP's qcc.
#   source ~/qnx800/qnxsdp-env.sh && make -C target            (x86_64, QEMU)
#   make -C target ARCH=aarch64le                               (Raspberry Pi 4 etc.)
ARCH ?= x86_64
ifeq ($(ARCH),aarch64le)
QCC_TARGET = gcc_ntoaarch64le
else
QCC_TARGET = gcc_ntox86_64
endif
CC = qcc -V$(QCC_TARGET)
CFLAGS = -O2 -Wall -Wextra -std=gnu11
OUT = build/$(ARCH)
PROGS = $(OUT)/jsc-demo

all: $(PROGS)

$(OUT)/jsc-demo: jsc-demo.c | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/kev2txt: kev2txt.c | $(OUT)
	$(CC) $(CFLAGS) -o $@ $< -ltraceparser

$(OUT):
	mkdir -p $@

clean:
	rm -rf build
.PHONY: all clean
