# Started by run.sh in the private server folder. Offsets fit only the pinned server.
# Hardware breakpoints, register and memory reads only. Nothing in the process is changed.
set pagination off
set confirm off
set debuginfod enabled off
set args /validatepath=run/ >../traced.json
starti
python
import gdb, json, struct
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)
trace = {'ghosts': None, 'selected': [], 'loaded': []}
pointers, errors, exits = [], [], []

def register(name):
    return int(gdb.selected_frame().read_register(name)) & 0xffffffffffffffff

def read(address, layout):
    return struct.unpack(layout, inf.read_memory(address, struct.calcsize(layout)).tobytes())

def describe(ghost):
    # Result fields the selector reads, then the 24-byte input stream records.
    time, score, respawns = read(ghost + 0x28, '<3i')
    array, count = read(ghost + 0x1a8, '<QI')
    if count > 1000:
        raise ValueError('unexpected stream count')
    streams = []
    for index in range(count):
        start, offset, version, ticks = read(array + 24 * index, '<I3i')
        streams.append({'startMs': start, 'offsetMs': offset, 'version': version, 'ticks': ticks})
    return {'timeMs': time, 'score': score, 'respawns': respawns, 'streams': streams}

def candidates():
    # 113a107 calls the selector with the replay in rdi.
    array, count = read(register('rdi') + 0x100, '<QI')
    if pointers or count > 100000:
        raise ValueError('expected one replay')
    pointers.extend(read(array, '<%dQ' % count))
    trace['ghosts'] = [describe(ghost) for ghost in pointers]

def selected():
    ghost = register('rax')
    trace['selected'].append(pointers.index(ghost) if ghost else None)

def loaded():
    # 1183c33 loads one stream record (rdi) of the driver's ghost (rcx) into the simulation.
    # The validator copies the ghost, so identify the record by its position in that ghost.
    ghost, record = register('rcx'), register('rdi')
    array, count = read(ghost + 0x1a8, '<QI')
    stream, rest = divmod(record - array, 24)
    if rest or not 0 <= stream < count:
        raise ValueError('loaded record is not in the ghost')
    trace['loaded'].append({'ghost': pointers.index(ghost) if ghost in pointers else None,
                            'stream': stream, **describe(ghost)})

class Observe(gdb.Breakpoint):
    def __init__(self, offset, read_state):
        super().__init__('*%d' % (base + offset), gdb.BP_HARDWARE_BREAKPOINT, internal=True)
        self.silent = True
        self.read_state = read_state

    def stop(self):
        try:
            self.read_state()
        except Exception as error:
            errors.append(repr(error))
        return False

Observe(0x113a107, candidates)
Observe(0x113a10c, selected)
Observe(0x1183c33, loaded)
gdb.events.exited.connect(lambda e: exits.append(getattr(e, 'exit_code', None)))
end
continue
python
if errors or exits != [0]:
    raise RuntimeError('incomplete trace, exits %s, errors %s' % (exits, errors[:3]))
# Written last, so a failed trace leaves no file.
with open('../trace.json', 'x') as f:
    json.dump(trace, f)
end
