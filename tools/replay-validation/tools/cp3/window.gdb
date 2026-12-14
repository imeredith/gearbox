set pagination off
set debuginfod enabled off
set disable-randomization off
starti
python
import gdb, struct
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)

def reg(name):
    return int(gdb.parse_and_eval('$'+name))

def read(addr, fmt):
    return struct.unpack(fmt, inf.read_memory(addr, struct.calcsize(fmt)))

def hit(offset, condition=None):
    bp = gdb.Breakpoint('*%d' % (base+offset), gdb.BP_HARDWARE_BREAKPOINT, internal=True)
    if condition:
        bp.condition = condition
    gdb.execute('continue', to_string=True)
    assert reg('pc') == base+offset
    bp.delete()

def scalar(i):
    return float(gdb.parse_and_eval('$xmm%d.v4_float[0]' % i))

def log(*args):
    print("CP3", *args)

# Check the event order independently of the physics window.
queued = []
class Event(gdb.Breakpoint):
    def stop(self):
        queued.append(reg("eax"))
        return False

Event("*%d" % (base+0x120b137), gdb.BP_HARDWARE_BREAKPOINT, internal=True)

hit(0xa54275, '$rcx >= 13300000000')
hit(0xa54d50)
hit(0xa555d0, '$eax == 1')
hit(0xa55729)
item = reg('r12')
log('layer, list present, flags', read(item+17, 'B')[0],
    bool(read(item+64, 'Q')[0]), hex(read(item+32, 'I')[0]))
hit(0xa55763)
assert read(item+17, "B")[0] == 1 and read(item+32, "I")[0] & 2
log('parent return', hex(read(reg('rbp')+8, 'Q')[0]-base),
    'tick, ns, dt', read(reg('rsi'), 'I')[0], reg('rdx'), scalar(0))
hit(0x936250)
log('return', hex(read(reg('rsp'), 'Q')[0]-base),
    'mode', read(reg('rdi')+0x7a3c, 'I')[0])
hit(0x93629d)
log("contact +0x10, +0x28", read(reg("r14")+16, "3f"), read(reg("r14")+40, "3f"))
hit(0x9364b7)
log('numerator, denominator, epsilon, min, multiplier', scalar(0), scalar(2),
    read(base+0x399e34, 'f')[0], read(base+0x399e90, 'f')[0], read(base+0x378190, 'd')[0])
hit(0x9364bb)
log('quotient', scalar(0))
hit(0x9364ed)
log('dt, clamped', scalar(13), scalar(3))
hit(0x93650a)
log('ns after addition', reg('rax'))
hit(0xa55768)
log('returned ms', reg('eax'))
hit(0xa557d1)
log('copied ms', read(reg('rcx')+reg('rax')+76, 'I')[0])
hit(0xcbc616)
log('initial ms', reg('r14d'))
hit(0xcbc716)
log('duplicate ms', reg('ecx'), reg('r14d'))
hit(0x120b226)
log('old, new trigger', read(reg('rax')+16, 'I')[0], reg('ebx'))
hit(0x120b101)
hit(0x120ac90)
log("queued through CP3", queued)
assert queued == [8608, 11068, 13308]
log('dispatch stack argument', read(reg('rsp'), 'I')[0])
hit(0x11fb950)
hit(0x11fbb0d)
log('absolute, starts', reg('ecx'), read(reg('r12')+8, 'I')[0], read(reg('rax')+8, 'I')[0])
hit(0x11fbb19)
log('relative', reg('ecx'), reg('r12d'))
assert reg("ecx") == reg("r12d") == 11108
end
continue
python print("All queued", queued)
