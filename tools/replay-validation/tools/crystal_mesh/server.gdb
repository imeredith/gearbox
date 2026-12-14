# Save the collision meshes the server holds at its first physics step to the
# folder OUT. Reads memory only. The offset is for the pinned executable only.
set pagination off
set debuginfod enabled off
starti
python
import gdb, os, re, struct
inf = gdb.selected_inferior()

def maps():
    with open('/proc/%d/maps' % inf.pid) as lines:
        return list(lines)

def read(address, size):
    try:
        return bytes(inf.read_memory(address, size))
    except gdb.MemoryError:
        return None

base = int(next(l.split('-')[0] for l in maps() if 'TrackmaniaServer' in l), 16)
# Every collision mesh is loaded by then.
gdb.execute('tbreak *%d' % (base+0x93c921))
end
continue
python
if not inf.pid:
    raise RuntimeError('the server stopped before the first physics step')
# A mesh starts with three arrays, each a pointer, a length and an equal capacity:
# vertices (12 bytes), triangles (16) and a third one as long as the triangles.
header = re.compile(rb'(?=(?:.{5}\0{3}|.{6}\0\0)(....)\1.{6}\0\0(....)\2.{6}\0\0\2\2)', re.S)
found = unread = 0
for line in maps():
    if 'rw-p' not in line or '/' in line:
        continue
    start, end = (int(v, 16) for v in line.split()[0].split('-'))
    memory = read(start, end-start)
    if memory is None:  # one protected page refuses the whole range
        pages = [read(page, 4096) for page in range(start, end, 4096)]
        unread += pages.count(None)
        memory = b''.join(page or bytes(4096) for page in pages)
    for match in header.finditer(memory):
        if match.start() % 8:
            continue
        v, nv, _, t, nt, _ = struct.unpack_from('<QIIQII', memory, match.start())
        if not (2 < nv < 200000 and 0 < nt < 400000):
            continue
        vertices, triangles = read(v, 12*nv), read(t, 16*nt)
        if vertices is None or triangles is None:
            continue
        corners = [c for row in struct.iter_unpack('<3I4x', triangles) for c in row]
        if max(corners) >= nv:
            continue
        with open('%s/%d-%d-%d' % (os.environ['OUT'], found, nv, nt), 'xb') as f:
            f.write(vertices+struct.pack('<%dI' % len(corners), *corners))
        found += 1
print('server meshes', found, 'unread pages', unread)
gdb.execute('kill')
if not found:
    raise RuntimeError('no mesh found')
end
