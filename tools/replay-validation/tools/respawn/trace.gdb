# Started by run.sh in the private server folder. Offsets fit only the pinned server.
# Execution breakpoints and memory reads only. Nothing in the process is changed.
set pagination off
set confirm off
set debuginfod enabled off
set disable-randomization off
set args /validatepath=run/ >../traced.json
starti
python
import gdb, json, struct
BITS = 0x1020
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)
trace = open('../trace.jsonl', 'w')

def log(event, **values):
    print(json.dumps({'event': event, **values}), file=trace, flush=True)

def reg(name):
    return int(gdb.parse_and_eval('(unsigned long)$'+name))

def read(addr, fmt):
    return struct.unpack(fmt, inf.read_memory(addr, struct.calcsize(fmt)).tobytes())

class At(gdb.Breakpoint):
    def __init__(self, offset, fn):
        super().__init__('*%d' % (base+offset), gdb.BP_HARDWARE_BREAKPOINT, internal=True)
        self.silent, self.fn = True, fn
    def stop(self):
        try:
            self.fn()
        except Exception as error:
            log('error', text=repr(error))
        return False

# Entry of the input copy: EDI now, ESI start, RDX decoded entries, ECX count, R8D offset.
first = gdb.Breakpoint('*%d' % (base+0x119f0f0), gdb.BP_HARDWARE_BREAKPOINT, internal=True)
gdb.execute('continue', to_string=True)
assert reg('pc') == base+0x119f0f0
caller = read(reg('rsp'), 'Q')[0]-base
count, offset = reg('rcx') & 0xffffffff, struct.unpack('i', struct.pack('I', reg('r8') & 0xffffffff))[0]
data = inf.read_memory(reg('rdx'), 32*count).tobytes()
words = [struct.unpack_from('I', data, 32*i)[0] for i in range(count)]
first.delete()
log('recording', caller='%x' % caller, entries=count, offsetMs=offset, firstWord=words[0],
    presses=[[i, offset+10*i, w & BITS] for i, w in enumerate(words) if w & BITS])

last, total = None, {'ticks': 0, 'shutTicks': 0, 'shutPressTicks': 0, 'bufferMismatches': 0}
now = player = None

def tick():
    # After the phase helper returns, just before the respawn bits are tested.
    global last, now, player
    now, rbp = reg('r13') & 0xffffffff, reg('rbp')
    if player not in (None, reg('r12')):
        raise ValueError('more than one player')
    player = reg('r12')
    gate, = read(rbp-0x30, 'I')
    word, = read(player+0x188, 'I')
    start, = read(player+0x218, 'i')
    rules, = read(read(rbp-0x1e8, 'Q')[0]+12, 'i')
    # The same entry selection as the copy at 119f0f0.
    index = 0
    if start != -1 and rules != -1 and now >= max(start, rules)-10:
        index = max(0, (now-max(start, rules)-offset)//10)
    total['ticks'] += 1
    total['bufferMismatches'] += word != (words[index] if index < count else 0)
    total['shutTicks'] += not gate
    total['shutPressTicks'] += not gate and bool(word & BITS)
    total['lastNow'] = now
    state = dict(phase=reg('rax') & 0xffffffff, gate=gate, raceStart=start, rulesStart=rules,
                 pressInBuffer=word & BITS, ownBuffer=reg('r15') == player+0x188)
    if gate and word & BITS:
        log('press', now=now, raceMs=now-start, bits=word & BITS)
    if gate:
        state['pressInBuffer'] = None
    if state != last:
        log('state', now=now, **state)
        last = state

def call():
    log('call', now=now, caller='%x' % (read(reg('rsp'), 'Q')[0]-base))

def returned():
    log('return', now=now, value=reg('rax') & 0xffffffff)

def counted():
    log('count', now=now, before=read(reg('rcx')+12, 'i')[0])

At(0x11eddb5, tick)
At(0x11efed0, call)
At(0x11edf94, returned)
At(0x12126be, counted)
gdb.events.exited.connect(lambda e: log('end', exitCode=getattr(e, 'exit_code', None), **total))
end
continue
