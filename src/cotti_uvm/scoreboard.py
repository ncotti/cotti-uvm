# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026  Nicolas Gabriel Cotti
"""Scoreboard.

The scoreboard has two analysis ports, one from the input monitor and one
from the output monitor.

Its job is to read the input, use the DUT's golden reference to get the
expected output, and then compare it with the actual output.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from pyuvm import (
    UVMConfigItemNotFound,
    uvm_get_port,
    uvm_peek_port,
    uvm_scoreboard,
    uvm_tlm_analysis_fifo,
)

from cotti_uvm.common.help import config_db_get

if TYPE_CHECKING:
    from cotti_uvm.sequencer import InputItem, OutputItem


class GoldenRef(ABC):
    """DUT's golden reference model. The __init__() function is free to be overloaded."""

    @abstractmethod
    def run(self, item: InputItem) -> object:
        """Take an input item, and return the expected output."""


class Scoreboard(uvm_scoreboard):
    """Compare the DUT's output with the expected output."""

    def build_phase(self) -> None:
        """Create two analysis fifos.

        One for the input analysis export and one for the output. Then,
        create two get ports to connect to those fifos from inside.
        """
        self.input_monitor_fifo = uvm_tlm_analysis_fifo("input_monitor_fifo", self)
        self.output_monitor_fifo = uvm_tlm_analysis_fifo("output_monitor_fifo", self)

        self.input_get_port = uvm_get_port("input_get_port", self)
        self.input_peek_port = uvm_peek_port("input_peek_port", self)
        self.output_get_port = uvm_get_port("output_get_port", self)

    def connect_phase(self) -> None:
        """Connect TLM FIFOs `get_export`s to the Scoreboard's internal `get_port`s."""
        self.input_get_port.connect(self.input_monitor_fifo.get_export)
        self.input_peek_port.connect(self.input_monitor_fifo.peek_export)
        self.output_get_port.connect(self.output_monitor_fifo.get_export)

    def end_of_elaboration_phase(self) -> None:
        """Get the golden reference model from the ConfigDB."""
        self.golden_ref = config_db_get("golden_ref")()
        try:
            self.on_pass = config_db_get("scoreboard_on_pass")
        except UVMConfigItemNotFound:
            self.on_pass = Scoreboard.default_on_pass

        try:
            self.on_fail = config_db_get("scoreboard_on_fail")
        except UVMConfigItemNotFound:
            self.on_fail = Scoreboard.default_on_fail

        self.passed_count = 0
        self.failed_count = 0

    def check_phase(self) -> None:
        """Compare expected vs. actual output.

        Get "N" all elements from the input that share the same timestamp,
        run it through the golden reference model, read "N" elements from the output,
        and then compare expected vs. actual output values.
        """
        # Get the complete list of outputs
        outputs = []
        while self.output_get_port.can_get():
            _, output = self.output_get_port.try_get()
            outputs.append(output)

        while self.input_get_port.can_get():
            _, item = self.input_get_port.try_get()

            items = [item]

            while self.input_peek_port.can_peek():
                _, next_item = self.input_peek_port.try_peek()

                if next_item.timestamp == item.timestamp:
                    _, next_item = self.input_get_port.try_get()
                    items.append(next_item)

                else:
                    break

            if len(items) == 1:
                expected_outputs = self.golden_ref.run(items[0])
            else:
                expected_outputs = self.golden_ref.run(items)

            for item in items:
                self._item_compare(item=item, outputs=outputs, expected_outputs=expected_outputs)

        if len(outputs) > 0:
            error_str = "Output vector is not empty. Unexpected outputs found:\n"
            for output in outputs:
                error_str += f"{output}\n"
            self.logger.error(error_str)
            self.failed_count += len(outputs)

    def report_phase(self) -> None:
        """Check the amount failed and passed tests.

        Fails the test on anything other than a perfect score (0 errors).
        """
        self.logger.info(
            "Total tests: %d\nPassed: %d\nFailed: %d",
            self.passed_count + self.failed_count,
            self.passed_count,
            self.failed_count,
        )

        if self.failed_count > 0:
            error_str = f"Failed tests: {self.failed_count}"
            self.logger.error(error_str)

            raise AssertionError(error_str)

    def _item_compare(
        self,
        item: InputItem,
        outputs: list[OutputItem],
        expected_outputs: list[OutputItem] | OutputItem,
    ) -> None:
        # Search in the output list for the first output with the same ID:
        if item.id is None:
            # The item is not expecting an output
            return

        if not isinstance(expected_outputs, list):
            expected_outputs = [expected_outputs]

        found_matching_id = False
        for i, output in enumerate(outputs):
            for j, expected_output in enumerate(expected_outputs):
                if (output.id == item.id) and (type(output) is type(expected_output)):
                    found_matching_id = True
                    outputs.pop(i)
                    expected_outputs.pop(j)
                    expected_output.id = item.id

                    if output == expected_output:
                        self.logger.debug(self.on_pass(item, expected_output))
                        self.passed_count += 1
                        break

                    self.logger.error(self.on_fail(item, output, expected_output))
                    self.failed_count += 1
                    break

            if found_matching_id:
                break

        if not found_matching_id:
            error_str = f"Input did not have any matching output:\n{item}"
            self.logger.error(error_str)
            self.failed_count += 1

    @staticmethod
    def default_on_pass(input_arg: InputItem, output: OutputItem) -> str:
        """Default string to be printed when output and expected output match."""
        return f"PASSED:\nInput: {input_arg}\nOutput: {output}\n"

    @staticmethod
    def default_on_fail(
        input_arg: InputItem, output: OutputItem, expected_output: OutputItem
    ) -> str:
        """Default string to be printed when output and expected output differ."""
        return f"FAILED:\nInput: {input_arg}\nOutput: {output}\nExpected output: {expected_output}"
