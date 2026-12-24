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

"""
DMX512 output through an FTDI USB serial adapter (FT232R, 0403:6001).

Port of dmx.cpp. Uses the libftdi C library directly, so neither a kernel
module nor an additional Python package is required.

Run this file directly to send a colour-fading test pattern to
RGB fixtures on DMX addresses 1, 5, 9 and 13.
"""

import ctypes
import math
import threading
import time

USB_VENDOR_ID = 0x0403
USB_PRODUCT_ID = 0x6001

# constants from ftdi.h
BITS_8 = 8
STOP_BIT_2 = 2
PARITY_NONE = 0
BREAK_OFF = 0
BREAK_ON = 1
SIO_DISABLE_FLOW_CTRL = 0

BAUDRATE = 250000
SLOT_TIME = 11.0 / BAUDRATE  # start bit + 8 data bits + 2 stop bits
MAX_CHANNELS = 512
MIN_CHANNELS = 19            # shortest frame sent, as in dmx.cpp
REFRESH_TIME = 0.025         # repeat the last frame if there is no new one


class DmxError(IOError):
    pass


def _load_libftdi():
    # libftdi 0.20 is what dmx.cpp links to; 1.x provides the same functions
    for name in ('libftdi.so.1', 'libftdi1.so.2'):
        try:
            lib = ctypes.CDLL(name)
            break
        except OSError:
            continue
    else:
        raise DmxError('libftdi not found, please install libftdi1 or libftdi1-2')

    context, integer = ctypes.c_void_p, ctypes.c_int
    lib.ftdi_new.argtypes = []
    lib.ftdi_new.restype = context
    lib.ftdi_free.argtypes = [context]
    lib.ftdi_free.restype = None
    lib.ftdi_get_error_string.argtypes = [context]
    lib.ftdi_get_error_string.restype = ctypes.c_char_p
    lib.ftdi_write_data.argtypes = [context, ctypes.c_char_p, integer]
    for function, count in (('ftdi_usb_open', 2),
                            ('ftdi_usb_reset', 0),
                            ('ftdi_set_baudrate', 1),
                            ('ftdi_set_line_property2', 4),
                            ('ftdi_setflowctrl', 1),
                            ('ftdi_setrts', 1),
                            ('ftdi_usb_purge_buffers', 0)):
        getattr(lib, function).argtypes = [context] + [integer] * count
    return lib


class DmxInterface(object):
    """The first FTDI adapter found, configured for 250 kbaud 8N2."""

    def __init__(self):
        self._lib = _load_libftdi()
        self._context = self._lib.ftdi_new()
        if not self._context:
            raise DmxError('ftdi_new failed')
        self._line_free = 0.0
        try:
            self._call('ftdi_usb_open', USB_VENDOR_ID, USB_PRODUCT_ID)
            self._call('ftdi_usb_reset')
            self._call('ftdi_set_baudrate', BAUDRATE)
            self._set_break(BREAK_OFF)
            self._call('ftdi_setflowctrl', SIO_DISABLE_FLOW_CTRL)
            self._call('ftdi_setrts', 0)
            self._call('ftdi_usb_purge_buffers')
        except DmxError:
            self.close()
            raise

    def _call(self, function, *args):
        result = getattr(self._lib, function)(self._context, *args)
        if result < 0:
            message = self._lib.ftdi_get_error_string(self._context) or b''
            raise DmxError('%s: %s (%d)' % (
                function, message.decode(errors='replace'), result))
        return result

    def _set_break(self, state):
        self._call('ftdi_set_line_property2',
                   BITS_8, STOP_BIT_2, PARITY_NONE, state)

    def send(self, channels):
        """Send one frame; channels[0] is DMX channel 1."""
        # The write returns while the adapter is still transmitting from its
        # buffer. A break issued too early would destroy the previous frame.
        delay = self._line_free - time.monotonic()
        if delay > 0:
            time.sleep(delay)

        frame = b'\0' + bytes(channels)  # start code 0: dimmer data
        self._set_break(BREAK_ON)
        self._set_break(BREAK_OFF)
        written = self._call('ftdi_write_data', frame, len(frame))
        self._line_free = time.monotonic() + len(frame) * SLOT_TIME + 0.001
        if written != len(frame):
            raise DmxError('short write: %d of %d bytes' % (written, len(frame)))

    def close(self):
        if self._context:
            self._lib.ftdi_free(self._context)  # also closes the USB device
            self._context = None


class DmxSender(object):
    """
    Sends the channel values from a background thread: new values at once,
    otherwise the last ones repeatedly, since fixtures expect a steady signal.
    """

    def __init__(self, channel_count=MIN_CHANNELS):
        if not 1 <= channel_count <= MAX_CHANNELS:
            raise ValueError('DMX supports 1 to %d channels' % MAX_CHANNELS)
        self._channels = bytes(max(channel_count, MIN_CHANNELS))
        self._condition = threading.Condition()
        self._updated = False
        self._running = True
        self.error = None  # set if the interface failed and sending stopped
        self._interface = DmxInterface()
        self._thread = threading.Thread(target=self._run, name='dmx', daemon=True)
        self._thread.start()

    def set_channels(self, channels):
        """Set all channel values; channels[0] is DMX channel 1."""
        channels = bytes(channels)
        if len(channels) > len(self._channels):
            raise ValueError('too many channels')
        with self._condition:
            self._channels = channels.ljust(len(self._channels), b'\0')
            self._updated = True
            self._condition.notify()

    def _run(self):
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(
                        lambda: self._updated or not self._running, REFRESH_TIME)
                    # an update that arrived just before close() is still sent
                    if not self._running and not self._updated:
                        return
                    self._updated = False
                    channels = self._channels
                self._interface.send(channels)
        except DmxError as error:
            self.error = error

    def close(self):
        with self._condition:
            self._running = False
            self._condition.notify()
        self._thread.join()
        self._interface.close()


def send_test_pattern(addresses=(1, 5, 9, 13)):
    """Fade the colours of RGB fixtures until interrupted."""
    angles = [1, 2, 3, 4, 5, 0.5, 1.5, 2.5, 3.5, 4.5, 6.5, 9.5]
    divisors = [100, 103, 105, 107, 109, 111, 113, 117, 123, 117, 131, 137]
    slots = [address - 1 + colour for address in addresses for colour in range(3)]
    sender = DmxSender(max(slots) + 1)
    try:
        while sender.error is None:
            channels = bytearray(max(slots) + 1)
            for k, slot in enumerate(slots):
                angles[k] += math.pi / divisors[k]
                channels[slot] = int(math.cos(angles[k]) * 127 + 127)
            sender.set_channels(channels)
            time.sleep(0.01)
        raise sender.error
    finally:
        sender.close()


if __name__ == '__main__':
    print('sending DMX test pattern, press Ctrl-C to stop')
    try:
        send_test_pattern()
    except KeyboardInterrupt:
        pass
    except DmxError as error:
        raise SystemExit('DMX error: %s' % error)
