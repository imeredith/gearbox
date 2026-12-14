        // Post-kinematic state, before force application. Preserve float bits.
        use std::io::Write;
        let mut frame = Vec::with_capacity(16 + 88 * self.bodies.len());
        frame.extend(t.to_le_bytes());
        frame.extend((self.bodies.len() as u32).to_le_bytes());
        let mut car = -1i32;
        for (i, body) in self.bodies.iter().enumerate() {
            if body.forces == ForceModels::Vehicle {
                car = if car == -1 { i as i32 } else { -2 };
            }
            let s = &body.state;
            for x in s.rot.to_array().into_iter().chain(s.pos.to_array())
                .chain(s.quat.to_array()).chain(s.vel.to_array()).chain(s.ang_vel.to_array())
            {
                frame.extend(x.to_le_bytes());
            }
        }
        frame.extend(car.to_le_bytes());
        std::io::stderr().write_all(&frame).unwrap();
