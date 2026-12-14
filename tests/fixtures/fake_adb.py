"""A tiny stand-in for `adb` used by the MCP stdio test. It never touches a device.

Devices: transport 1 = USB serial phone1234, transport 2 = wireless 192.0.2.30:5555 (tablet1234).
"""
import struct
import sys
import zlib

DEVICES = {'1': ('phone1234', 'phone1234'), '2': ('192.0.2.30:5555', 'tablet1234')}


def chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)


PNG = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 2, 1, 8, 2, 0, 0, 0))
       + chunk(b'IDAT', zlib.compress(b'\0\xff\0\0\0\xff\0')) + chunk(b'IEND', b''))


def main(argv):
    transport = serial = None
    while argv and argv[0] in {'-H', '-P', '-t', '-s'}:
        flag, value, argv = argv[0], argv[1], argv[2:]
        if flag == '-t':
            transport = value
        elif flag == '-s':
            serial = value
    if argv[:1] == ['--version']:
        print('Android Debug Bridge version 1.0.41\nVersion 99.0.0-fake')
        return 0
    if argv[:2] == ['devices', '-l']:
        print('List of devices attached')
        for tid, (name, _) in DEVICES.items():
            print(f'{name} device product:fake model:Fake transport_id:{tid}')
        return 0
    if serial is not None:
        transport = next((tid for tid, (name, _) in DEVICES.items() if name == serial), None)
    if transport not in DEVICES:
        print('adb: device not found', file=sys.stderr)
        return 1
    if argv == ['shell', 'getprop', 'ro.serialno']:
        print(DEVICES[transport][1])
        return 0
    if argv == ['exec-out', 'screencap', '-p']:
        sys.stdout.buffer.write(PNG)
        return 0
    print(f'fake adb: unsupported {argv}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
