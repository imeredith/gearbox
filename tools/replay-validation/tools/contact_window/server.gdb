# Log every vehicle contact solve between two server times, or with
# STAGE=before-solver every sorted contact list. WINDOW="LO HI" in ms, OUT is
# the output file. Offsets are for the pinned executable only.
set pagination off
set debuginfod enabled off
starti
python
import gdb, json, os, struct
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)
lo, hi = (int(x)*1000000 for x in os.environ['WINDOW'].split())
out = open(os.environ['OUT'], 'w')
now, error = None, None
before_solver = os.environ.get('STAGE') == 'before-solver'
kind = gdb.BP_BREAKPOINT
if before_solver:
    # Two breakpoints fit in the CPU's four debug registers, so GDB never has to
    # write to the server and refuses to. The solver stage needs seven.
    kind = gdb.BP_HARDWARE_BREAKPOINT
    for setting in ('displaced-stepping', 'may-write-registers', 'may-write-memory'):
        gdb.execute(f'set {setting} off')

def reg(name):
    return int(gdb.newest_frame().read_register(name)) & (2**64-1)

def lanes(name, n):
    value = gdb.newest_frame().read_register(name)['v4_int32']
    return [int(value[i]) & 0xffffffff for i in range(n)]

def read(addr, fmt):
    fmt = '<'+fmt
    return list(struct.unpack(fmt, inf.read_memory(addr, struct.calcsize(fmt))))

def emit(kind, **fields):
    out.write(json.dumps(dict(k=kind, t=now, **fields))+'\n')

class Probe(gdb.Breakpoint):
    def __init__(self, offset, log):
        super().__init__('*%d' % (base+offset), type=kind, internal=True)
        self.log = log

    def stop(self):
        global error
        try:
            self.log()
        except Exception as e:
            error = repr(e)
        return error is not None

def clock():
    global now
    now = reg('rax')
    for probe in window:
        probe.enabled = lo <= now <= hi

def enter():
    dyna, records, n = reg('rdi'), reg('rsi'), reg('rdx') & 0xffffffff
    states, slots, models = (read(dyna+o, 'Q')[0] for o in (0x70, 0xb0, 0x10))

    def body(handle):
        slot = read(slots+4*handle, 'I')[0]
        return dict(slot=slot, state=read(states+88*slot, '22I'),
                    center=read(read(models+8*slot, 'Q')[0]+0x40, '3I'))

    emit('enter', n=n, weights=read(reg('rcx'), '%dI' % n), mass=lanes('xmm0', 1),
         inverse=lanes('xmm1', 2)+lanes('xmm2', 1))
    for i in range(n):
        contact = read(records+8*i, 'Q')[0]
        car, other = (read(p+0x38, 'Q')[0] for p in read(contact, '2Q'))
        if i == 0:
            emit('car', **body(read(car+0xa0, 'I')[0]))
        moving = read(other+0x10, 'B')[0]
        handle = read(other+0xa0, 'I')[0]
        emit('contact', i=i, point=read(contact+0x28, '3I'), normal=read(contact+0x1c, '3I'),
             other=body(handle) if moving and handle != 0xffffffff else None)

def speed():
    emit('speed', i=reg('r15'), vn=lanes('xmm1', 1), other=read(reg('rbp')-0x58, '3I'))

def rows():
    # Point, normal, bias, mass factor and impulse. Skip the body slot at +0.
    emit('rows', rows=[read(reg('rbx')+40*i+4, '9I') for i in range(reg('r13') & 0xffffffff)])

def solved():
    emit('pass', vel=read(reg('r14')+0x40, '6I'))

def sorted_list():
    records, n = reg('r14'), reg('r15')
    emit('list', n=n)
    for i in range(n):
        contact = records+88*i
        entry = read(contact+8, 'Q')[0]
        car_material, material, flags = read(contact+0x50, '2HI')
        emit('contact', i=i, item=read(read(entry+0x38, 'Q')[0]+0x1c, 'I')[0],
             placement=read(entry+8, '12I'), point=read(contact+0x28, '3I'),
             # The second point is stale memory unless flag 2 selects it.
             other_point=read(contact+0x40, '3I') if flags & 2 else None,
             normal=read(contact+0x1c, '3I'), penetration=read(contact+0x10, '3I'),
             material=material, car_material=car_material, flags=flags & 3)

Probe(0x93c921, clock)
if before_solver:
    window = [Probe(0xa55293, sorted_list)]
else:
    window = [Probe(0x93a740, enter), Probe(0x93acb7, speed), Probe(0x93acdd, rows)]
    window += [Probe(o, solved) for o in (0x93acf5, 0x93ad1d, 0x93ad45)]
    # Final state. Reached once after the fourth pass or an early residual exit.
    window.append(Probe(0x93ad6d, lambda: emit('done', vel=read(reg('r14')+0x40, '6I'))))
end
continue
python
out.close()
if error or int(gdb.parse_and_eval('$_exitcode')) != 0:
    raise RuntimeError(error or 'server failed')
end
