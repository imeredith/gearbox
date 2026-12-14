# Started by run.sh in the private server folder. Offsets fit only the pinned server.
# One hardware breakpoint, register and memory reads only. Nothing in the process is changed.
# run.sh sets FROM and TO, the first and last race time in ms to keep.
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
trace = {'ticks': 0, 'first': None, 'last': None, 'changes': []}
errors, exits = [], []

def register(name):
    return int(gdb.selected_frame().read_register(name)) & 0xffffffffffffffff

def read(address, layout):
    return struct.unpack(layout, inf.read_memory(address, struct.calcsize(layout)).tobytes())

def tick():
    # The control record for this tick is ready at r15. r13 is the server clock.
    start = read(register('r12') + 0x218, '<i')[0]
    race = (register('r13') & 0xffffffff) - start
    if start <= 0 or not FROM <= race <= TO:
        return
    has = read(register('rbp') - 0x30, '<I')[0]
    bits, steer, gas, brake = read(register('r15'), '<I3f')
    now = {'has': has, 'bits': bits, 'steer': steer, 'gas': gas, 'brake': brake}
    if not trace['ticks']:
        trace['first'] = race
    trace['ticks'] += 1
    trace['last'] = race
    changes = trace['changes']
    if not changes or {**changes[-1], **now} != changes[-1]:
        changes.append({'race': race, **now})

class Tick(gdb.Breakpoint):
    def stop(self):
        try:
            tick()
        except Exception as error:
            errors.append(repr(error))
        return False

Tick('*%d' % (base + 0x11eddb5), gdb.BP_HARDWARE_BREAKPOINT, internal=True).silent = True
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
