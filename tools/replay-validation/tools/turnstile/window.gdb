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

def body(ms):
    assert reg('rax') == ms*1000000
    ptr, count = read(reg('rdi')+112, '<QI')
    hit(0x93cafb)
    car = ptr+88*(count-1)
    print(ms, count, list(read(car,'22I')))
    return car

hit(0x93c921, '$rax == 92920000000')
car = body(92920)
guard = gdb.Breakpoint('*%d' % (base+0x93c921), gdb.BP_HARDWARE_BREAKPOINT, internal=True)
hit(0xa55846)
hit(0x93a740)
print('contact caller return %x' % (read(reg('rsp'),'Q')[0]-base), reg('r8d'), read(car+64,'6f'))
for i in range(5):
    hit(0x93abb1)
    flag = read(reg('rax')+16,'B')[0]
    handle = read(reg('rax')+160,'I')[0] if flag else None
    print('input', reg('r15'), flag, handle)
    if flag and handle != 0xffffffff:
        hit(0x9349a0)
        print('point caller return %x' % (read(reg('rsp'),'Q')[0]-base),reg('esi'),read(reg('rdx'),'3f'))
        hit(0x9349e1)
        print('slot',reg('r8'),'center',read(reg('rdi')+64,'3f'))
        hit(0x93ac0e)
    else:
        hit(0x93ac60)
    hit(0x93acbb)
    print('other',read(reg('rbp')-88,'3f'),'vn',float(gdb.parse_and_eval('$xmm1.v4_float[0]')))
    gdb.execute('stepi',to_string=True)
    print('next %x' % (reg('pc')-base))
    if reg("pc") == base+0x93ab47:
        continue
    assert reg("pc") == base+0x93acc1
    hit(0x93aa54)
    print('weight',read(reg('r9')+4*reg('r15'),'f')[0])
for i in range(4):
    hit(0x93ae50)
    ret = read(reg('rsp'),'Q')[0]
    print('solve caller return %x' % (ret-base),reg('ecx'))
    if not i:
        for j in range(reg('ecx')):
            print('row',read(reg('rdx')+40*j,'I9f'))
        for j in range(4):
            hit(0x93af91)
            print("vx store",reg("rcx")//40,read(car+64,"f")[0], float(gdb.parse_and_eval("$xmm15.v4_float[0]")))
    hit(ret-base)
    print('pass',read(car+64,'6f'))
hit(0x93ae4e)
print('exit',read(car+64,'6f'))
gdb.execute('continue',to_string=True)
guard.delete()
body(92920)
hit(0x93c921)
body(92930)
end
continue
