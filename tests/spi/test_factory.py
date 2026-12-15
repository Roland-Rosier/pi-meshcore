# Copyright 2026 Roland Rosier
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# see the License for the specific language governing permissions and
# limitations under the License.

"""Tests for Plan-21 Issue 5: the SPI factory and protocol docstrings document
the RuntimeError contract ("SPI bus not opened. Call open() first.").

These tests pin the documentation contract so the factory ``create()`` methods
and the ``SpiBus`` protocol surface the RuntimeError message that callers must
follow the create() -> open() lifecycle.
"""

from pi_lora.drivers.spi.bus import SpiBus
from pi_lora.drivers.spi.factory import RealSpiBusFactory, SpiBusFactory


class TestFactoryDocstringRuntimeErrorContract:
    """Plan-21 Issue 5: factory/protocol docstrings document the RuntimeError."""

    def test_factory_docstring_documents_runtime_error(self) -> None:
        """The factory docstrings and SpiBus protocol document the RuntimeError.

        ``SpiBusFactory.create.__doc__``, ``RealSpiBusFactory.create.__doc__``,
        and the ``SpiBus`` protocol docstring must all mention the RuntimeError
        contract ("SPI bus not opened. Call open() first.").
        """
        factory_doc = SpiBusFactory.create.__doc__
        assert factory_doc is not None
        assert "RuntimeError" in factory_doc
        assert "SPI bus not opened" in factory_doc

        real_factory_doc = RealSpiBusFactory.create.__doc__
        assert real_factory_doc is not None
        assert "RuntimeError" in real_factory_doc
        assert "SPI bus not opened" in real_factory_doc

        bus_doc = SpiBus.__doc__
        assert bus_doc is not None
        assert "SPI bus not opened" in bus_doc
