# Started by run.sh in the private server folder. Offsets fit only the pinned server.
# Hardware breakpoints and register reads only. Nothing in the process is changed.
set pagination off
set confirm off
set debuginfod enabled off
set args /validatepath=run/ >../traced.json
starti
python
import gdb, json
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)
layers, errors, exits = [], [], []

class At(gdb.Breakpoint):
    def __init__(self, offset, fn):
        super().__init__('*%d' % (base+offset), gdb.BP_HARDWARE_BREAKPOINT, internal=True)
        self.silent, self.fn = True, fn
    def stop(self):
        try:
            self.fn(gdb.newest_frame())
        except Exception as error:
            errors.append(repr(error))
        return False

def bits(frame, register):
    return int(frame.read_register(register)['v4_int32'][0]) & 0xffffffff

def number(frame, register):
    return float(frame.read_register(register)['v4_float'][0])

def layer(frame):
    # Entry of 16f6060(crystal, groups, seed, scope, from, to)
    layers.append({'from': number(frame, 'xmm0'), 'to': number(frame, 'xmm1'),
                   'seed': int(frame.read_register('rdx')) & 0xffffffff, 'draws': 0, 'first': []})

def draw(frame):
    # Return of its call to the random helper 1ab5850
    last = layers[-1]
    last['draws'] += 1
    if last['draws'] <= 3:
        last['first'].append('%#010x' % bits(frame, 'xmm0'))

At(0x16f6060, layer)
At(0x16f6126, draw)
gdb.events.exited.connect(lambda e: exits.append(getattr(e, 'exit_code', None)))
end
continue
python
if errors or exits != [0]:
    raise RuntimeError('incomplete trace, exits %s, errors %s' % (exits, errors[:3]))
# Written last, so a failed trace leaves no file.
with open('../layers.jsonl', 'x') as f:
    f.writelines(json.dumps(l)+'\n' for l in layers)
end
