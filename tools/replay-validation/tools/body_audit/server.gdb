set pagination off
set debuginfod enabled off
starti
python
import gdb, struct
inf = gdb.selected_inferior()
with open('/proc/%d/maps' % inf.pid) as maps:
    base = int(next(l.split('-')[0] for l in maps if 'TrackmaniaServer' in l), 16)
out = open("server.bin", "wb")
pending = None

class Before(gdb.Breakpoint):
    def stop(self):
        global pending
        frame = gdb.newest_frame()
        d = int(frame.read_register("rdi"))
        t = int(frame.read_register("rax"))
        ptr, n = struct.unpack("<QI", inf.read_memory(d+112, 12))
        if pending is not None or n > 10000:
            return True
        pending = (ptr, n, t)
        return False

class After(gdb.Breakpoint):
    def stop(self):
        global pending
        ptr, n, t = pending
        pending = None
        out.write(struct.pack("<qI", t, n))
        if n:
            out.write(inf.read_memory(ptr, 88*n))
        return False

Before("*%d" % (base+0x93c921))
After("*%d" % (base+0x93cafb))
end
continue
python
out.close()
if pending is not None or int(gdb.parse_and_eval("$_exitcode")) != 0:
    raise RuntimeError("incomplete validation")
end
