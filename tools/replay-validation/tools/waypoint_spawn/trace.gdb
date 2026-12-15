# Started by run.sh in the private server folder. Offsets fit only the pinned server
# (SHA-256 3b6107824feea402...0d779). Four hardware breakpoints, register and memory
# reads only. Nothing in the process is changed. server.sh writes $STOP, then interrupts
# the server once the map has loaded. The trace is written to $OUT only if it is complete
# and that interrupt is what stopped it: any other signal or stop refuses it.
set pagination off
set confirm off
set debuginfod enabled off
handle SIGINT stop nopass
starti
python
import gdb, json, os, struct
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)
events, errors, pending, exits, stops = [], [], [], [], []
live = open(os.environ['LIVE'], 'w')

def log(event):
    events.append(event)
    print(json.dumps(event), file=live, flush=True)

def reg(name):
    return int(gdb.parse_and_eval('(unsigned long)$' + name))

def rd(address, fmt):
    return struct.unpack(fmt, inf.read_memory(address, struct.calcsize(fmt)).tobytes())

def words(address, n):
    return ['%08x' % w for w in rd(address, '<%dI' % n)]

def layers(array, n):
    # The crystal's layer list: pointers to layers with their kind at +8.
    if n > 4096:
        raise RuntimeError('implausible layer count %d' % n)
    out = []
    for layer in (rd(array, '<%dQ' % n) if n else ()):
        kind, = rd(layer + 8, '<I')
        row = {'kind': kind, 'enabled': rd(layer + 0x30, '<I')[0]}
        if kind == 15:    # position, then yaw, pitch and roll in degrees
            row['bits'] = words(layer + 0x48, 6)
        elif kind == 16:  # position only
            row['bits'] = words(layer + 0x48, 3)
        elif kind == 18:  # light model references and 52-byte records
            row['refs'], = rd(layer + 0x50, '<I')
            row['records'], = rd(layer + 0x60, '<I')
        out.append(row)
    return out

class At(gdb.Breakpoint):
    def __init__(self, offset, fn):
        super().__init__('*%d' % (base + offset), gdb.BP_HARDWARE_BREAKPOINT, internal=True)
        self.silent, self.fn = True, fn
    def stop(self):
        try:
            self.fn()
        except Exception as error:
            errors.append(repr(error))
        return False

# 18d9ca0(model, pose out) looks up an item's spawn. Its two known calls return here.
RETURNS = {0xc0c023: 'c0c01e', 0xc0cad5: 'c0cad0'}

def item():
    back = rd(reg('rsp'), '<Q')[0] - base
    if back not in RETURNS:
        raise RuntimeError('spawn lookup called from %#x' % back)
    crystal, = rd(reg('rdi') + 0x20, '<Q')
    pending.append((back, reg('rsi'), layers(*rd(crystal + 0xf0, '<QI')) if crystal else None))

def item_return(offset):
    def f():
        if not pending or pending[-1][0] != offset:
            raise RuntimeError('return at %#x without its lookup' % offset)
        _, pose, found = pending.pop()
        log({'event': 'item', 'at': RETURNS[offset], 'found': reg('rax') & 1,
             'pose': words(pose, 12), 'layers': found})
    return f

def block():
    # Before the custom block loop over the layer list (rax, rcx).
    log({'event': 'block', 'layers': layers(reg('rax'), reg('rcx') & 0xffffffff)})

At(0x18d9ca0, item)
for offset in RETURNS:
    At(offset, item_return(offset))
At(0xc0bc00, block)
gdb.events.exited.connect(lambda e: exits.append(getattr(e, 'exit_code', None)))
# Breakpoint stops return False and end in no stop event, so only real stops are listed.
gdb.events.stop.connect(lambda e: stops.append(
    e.stop_signal if isinstance(e, gdb.SignalEvent) else type(e).__name__))
end
continue
python
problems = list(errors[:3])
if exits or not inf.pid:
    problems.append('the server stopped by itself, exit %s' % exits)
if pending:
    problems.append('%d spawn lookups without a return' % len(pending))
if stops != ['SIGINT']:
    problems.append('stopped by %s, not only by the SIGINT of server.sh' % (stops or 'nothing'))
if not os.path.exists(os.environ['STOP']):
    problems.append('server.sh never sent its SIGINT')
if inf.pid:
    gdb.execute('kill')
if problems:
    raise RuntimeError('incomplete trace: %s' % '; '.join(problems))
# Written last, so a failed trace leaves no file.
with open(os.environ['OUT'], 'x') as f:
    f.writelines(json.dumps(e) + '\n' for e in events)
    f.write(json.dumps({'event': 'end', 'items': sum(e['event'] == 'item' for e in events),
                        'blocks': sum(e['event'] == 'block' for e in events)}) + '\n')
end
