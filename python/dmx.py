#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 
# Copyright 2016,2026 Dr. Klaus Schaefer.
#
# This is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3, or (at your option)
# any later version.
#
# This software is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this software; see the file COPYING.  If not, write to
# the Free Software Foundation, Inc., 51 Franklin Street,
# Boston, MA 02110-1301, USA.

import time

import numpy
from gnuradio import gr

from .dmx_ftdi import DmxSender

# Slightly shorter than the 20 ms of the nominal 50 Hz sample rate
SAMPLE_TIME = 0.0195


class dmx(gr.sync_block):
    """
    DMX driver sink block for RGB fixtures on an FTDI USB-DMX adapter

    There are three float inputs (red, green, blue; 0.0 to 1.0) per fixture.
    addresses: DMX start address (address of the red channel) of each fixture

    Default: RGB LEDs on DMX channels 1/2/3 and 7/8/9 and 13/14/15
    Par56LED switch settings group one:10000000 group two:11100000 group three:10110000
    """
    def __init__(self, addresses=(1, 7, 13)):
        addresses = [int(address) for address in addresses]
        if not addresses:
            raise ValueError('at least one DMX address is required')
        if min(addresses) < 1 or max(addresses) > 510:
            raise ValueError('DMX addresses of RGB fixtures must be 1 to 510')

        gr.sync_block.__init__(self,
            name="dmx",
            in_sig=[numpy.float32] * (3 * len(addresses)),
            out_sig=None)

        self._slots = [address - 1 + colour
                       for address in addresses for colour in range(3)]
        self._channels = numpy.zeros(max(self._slots) + 1, numpy.uint8)
        self._next_sample = 0.0
        # open the adapter here, so that a problem is reported immediately
        self._sender = DmxSender(len(self._channels))

    def start(self):
        if self._sender is None:  # flowgraph restarted
            self._sender = DmxSender(len(self._channels))
        return True

    def stop(self):
        if self._sender is not None:
            self._sender.close()
            self._sender = None
        return True

    def work(self, input_items, output_items):
        if self._sender.error is not None:
            gr.log.error('dmx: %s' % self._sender.error)
            return -1  # stop the flowgraph

        values = numpy.array([item[0] for item in input_items])
        values = numpy.nan_to_num(numpy.clip(values, 0.0, 1.0))
        self._channels[self._slots] = (values * 255).astype(numpy.uint8)
        self._sender.set_channels(self._channels)

        # wait for the end of this sample period; do not catch up after a stall
        now = time.monotonic()
        self._next_sample = max(self._next_sample + SAMPLE_TIME, now)
        time.sleep(self._next_sample - now)
        return 1
