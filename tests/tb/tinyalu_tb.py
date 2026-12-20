# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026  Nicolas Gabriel Cotti

from __future__ import annotations

import logging
import random
from enum import IntEnum

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.queue import QueueEmpty
from cocotb.triggers import FallingEdge, First, Timer

from cotti_uvm import (
    Bfm,
    Coverage,
    GoldenRef,
    InputItem,
    OutputItem,
    Sequence,
    Tester,
    bfm_monitor,
)


class AluMode(IntEnum):
    """Legal ops for the TinyALU, except mul."""
    ADD = 1
    AND = 2
    XOR = 3
    MUL = 4


class AluSeqItem(InputItem):
    """TinyAlu sequence item"""

    def __init__(self, item_id: int = 0, a: int = 0, b: int = 0, mode: AluMode = AluMode.ADD):
        super().__init__(item_id=item_id)
        self.a = a
        self.b = b
        self.mode = mode

    async def delay(self) -> None:
        await Timer(20, "ns")

    def __eq__(self, other):
        return (self.a == other.a) and (self.b == other.b) and (self.mode == other.mode)

    def __str__(self):
        return (
            f"Normal op. In_ID: {self.id} A: 0x{self.a:02x} "
            f"OP: {self.mode.name} ({self.mode.value}) B: 0x{self.b:02x}"
        )

class AluMulItem(InputItem):

    def __init__(self, item_id: int = 0, a: int = 0, b: int = 0):
        super().__init__(item_id=item_id)
        self.a = a
        self.b = b
        self.mode = AluMode.MUL

    async def delay(self) -> None:
            await Timer(20, "ns")

    def __eq__(self, other):
        return (self.a == other.a) and (self.b == other.b)

    def __str__(self):
        return (
            f"Mul op. In_ID: {self.id} A: 0x{self.a:02x} "
            f"OP: {self.mode.name} ({self.mode.value}) B: 0x{self.b:02x}"
        )


class AluResult(OutputItem):
    def __init__(self, item_id:int =0, result: int = 0):
        super().__init__(item_id=item_id)
        self.result = result

    def __eq__(self, other):
        return self.result == other.result

    def __str__(self):
        return f"Out_ID: {self.id}, result: {self.result}"

class AluMulResult(AluResult):
    """ALU mul result"""


class AluGoldenRef(GoldenRef):
    def run(self, item: AluSeqItem|AluMulItem) -> AluResult | AluMulItem:
        """DUT's golden reference model"""

        if (isinstance(item, AluSeqItem)):
            if item.mode == AluMode.ADD:
                result = item.a + item.b
            elif item.mode == AluMode.AND:
                result = item.a & item.b
            elif item.mode == AluMode.XOR:
                result = item.a ^ item.b

            return AluResult(result=result)
        else:
            result = item.a * item.b
            return AluMulResult(result=result)


class TinyAluBfm(Bfm):
    """TinyAlu BFM"""

    @bfm_monitor
    async def concurrent_assertion_single_cycle_done(self):
        """Done output signal can only be asserted for a single cycle."""
        while True:
            await self.dut.done.rising_edge
            await self.dut.clk.rising_edge
            assert bool(self.dut.done.value)
            await Timer(1, "ps")
            assert not bool(self.dut.done.value)

    @bfm_monitor
    async def concurrent_assertion_done_negated(self):
        """Result output can only change when "done" output is set."""
        while True:
            await First(self.dut.done.value_change, self.dut.doneN.value_change)
            assert self.dut.done.value != self.dut.doneN.value

    async def reset(self):
        await FallingEdge(self.dut.clk)
        self.dut.reset_n.value = 0
        self.dut.A.value = 0
        self.dut.B.value = 0
        self.dut.op.value = 0
        await FallingEdge(self.dut.clk)
        self.dut.reset_n.value = 1

    def on_start(self):
        c = Clock(cocotb.top.clk, 4, "ns")
        c.start()

    async def input_driver(self) -> None:
        self.dut.start.value = 0
        self.dut.A.value = 0
        self.dut.B.value = 0
        self.dut.op.value = 0
        while True:
            await FallingEdge(self.dut.clk)
            st = int(self.dut.start.value)
            dn = int(self.dut.done.value)
            if st == 0 and dn == 0:
                try:
                    op = self.input_driver_queue.get_nowait()
                    self.dut.A.value = op.a
                    self.dut.B.value = op.b
                    self.dut.op.value = op.mode
                    self.dut.start.value = 1
                except QueueEmpty:
                    continue
            elif st == 1 and dn == 1:
                self.dut.start.value = 0

    @bfm_monitor
    async def input_monitor(self) -> None:
        prev_start = 0
        seq_id = 1
        mul_id = 1
        while True:
            await FallingEdge(self.dut.clk)
            start = int(self.dut.start.value)
            if start == 1 and prev_start == 0:
                a = int(self.dut.A.value)
                b = int(self.dut.B.value)
                mode = AluMode(self.dut.op.value)
                if (mode != AluMode.MUL):
                    cmd_tuple = AluSeqItem(item_id=seq_id, a=a, b=b, mode=mode)
                    seq_id += 1
                else:
                    cmd_tuple = AluMulItem(item_id=mul_id, a=a, b=b)
                    mul_id += 1
                self.input_monitor_queue.put_nowait(cmd_tuple)
            prev_start = start

    @bfm_monitor
    async def output_monitor(self) -> None:
        prev_done = 0
        last_mode = AluMode.ADD
        seq_id = 1
        mul_id = 1

        while True:
            await FallingEdge(self.dut.clk)
            start = int(self.dut.start.value)
            done = int(self.dut.done.value)

            if (start):
                last_mode = AluMode(self.dut.op.value)

            if prev_done == 0 and done == 1:
                result = int(self.dut.result.value)
                if (last_mode == AluMode.MUL):
                    item = AluMulResult(item_id=mul_id, result=result)
                    mul_id += 1
                else:
                    item = AluResult(item_id=seq_id, result=result)
                    seq_id += 1
                self.output_monitor_queue.put_nowait(item)
            prev_done = done


class TinyAluCoverage(Coverage):
    """Coverage for the TinyAlu."""

    coverage_enum = AluMode
    min_coverage_percentage = 100

    def on_start(self):
        self.min_coverage_percentage = 85

    def item_to_coverage(self, item: AluSeqItem, output) -> AluMode:
        return item.mode


class RandomSeq(Sequence):
    def items(self) -> list[AluSeqItem]:
        out = []
        for i in range(50):
            mode = random.choice(list(AluMode))
            item = AluSeqItem(a=random.randint(0, 255), b=random.randint(0, 255), mode=mode)
            out.append(item)
        return out


class MaxSeq(Sequence):
    def items(self) -> list[AluSeqItem]:
        out = []
        for mode in list(AluMode):
            item = AluSeqItem(a=0xFF, b=0xFF, mode=mode)
            out.append(item)
        return out


class ShortSeq(Sequence):
    def items(self):
        return [AluSeqItem(a=0xAA, b=0xBB, mode=AluMode.ADD)]


@pyuvm.test()
class RandomTest(Tester):
    bfm = TinyAluBfm
    golden_ref = AluGoldenRef
    sequence = RandomSeq
    coverage = TinyAluCoverage
    end_delay_ns = 40
    log_level = logging.INFO


@pyuvm.test()
class MaxTest(Tester):
    bfm = TinyAluBfm
    golden_ref = AluGoldenRef
    sequence = [MaxSeq, RandomSeq, ShortSeq]
    coverage = TinyAluCoverage
    end_delay_ns = 40
    log_level = logging.DEBUG
