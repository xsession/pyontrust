"""USB traffic: from the computer's own record (usbmon), from capture files, and from the wire; and USB-C Power Delivery.

- :mod:`~pyontrust.analysis.usb.capture`      pcap / pcapng files and Linux' usbmon
- :mod:`~pyontrust.analysis.usb.packets`      low and full speed from samples of D+ and D-, packets, transactions
- :mod:`~pyontrust.analysis.usb.transfers`    what the transfers mean: descriptors, requests, classes, mistakes
- :mod:`~pyontrust.analysis.usb.pd`           Power Delivery from samples of the CC line
- :mod:`~pyontrust.analysis.usb.examples`     made-up captures, to try the pages without hardware
"""
