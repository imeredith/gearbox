# Started by compare.py in a private server folder. Offsets fit only the pinned server.
# Execution breakpoints and memory reads only. Nothing in the process is changed.
set pagination off
set confirm off
set debuginfod enabled off
set disable-randomization off
set args /validatepath=run/ >../server.json
starti
python
import gdb, json, struct
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)
trace = open('../trace.jsonl', 'w')

def log(event, **values):
    print(json.dumps({'event': event, **values}), file=trace, flush=True)

def reg(name):
    return int(gdb.parse_and_eval('(unsigned long)$'+name))

def word(addr):
    return struct.unpack('<i', inf.read_memory(addr, 4).tobytes())[0]

def signed(value):
    return struct.unpack('<i', struct.pack('<I', value & 0xffffffff))[0]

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

# Both run-relative subtractions in the checkpoint event handler, before and after.
At(0x11fbb0d, lambda: log('absolute', ms=signed(reg('rcx')),
                         starts=[word(reg('r12')+8), word(reg('rax')+8)]))
At(0x11fbb19, lambda: log('relative', ms=[signed(reg('rcx')), signed(reg('r12'))]))
gdb.events.exited.connect(lambda e: log('end', exitCode=getattr(e, 'exit_code', None)))
end
continue
