//! Indexed face cleanup for crystal groups repeated by the collision loader.
//!
//! The loader welds near vertices, splits edges at vertices that lie on them
//! and drops collapsed faces. Faces that share an edge are always rebuilt
//! together. List order is significant: it selects the surviving vertex, the
//! order of rebuilt faces and therefore the final triangle order.
use crate::crystal::{Geometry, discard_marked};
use crate::crystal_deformation::{EPS, difference, length, near, on_edge};
use std::collections::{HashMap, HashSet};

pub(crate) type Face = (Vec<u32>, i32);

fn sides(face: &[u32]) -> impl Iterator<Item = [u32; 2]> + '_ {
    (0..face.len()).map(|i| [face[i], face[(i + 1) % face.len()]])
}

fn key([a, b]: [u32; 2]) -> [u32; 2] {
    [a.min(b), a.max(b)]
}

/// Where the collision loader stores the vertices of one mesh and which way
/// its edges run. A split starts from the first end of an edge, and a weld
/// sorts the ends by storage slot, so both affect the rebuilt faces.
#[derive(Default)]
pub(crate) struct Slots {
    /// Another modifier or a cleanup changed the mesh in a way that is not
    /// followed here.
    pub unknown: bool,
    next: u32,
    vertices: Vec<Vec<u32>>,
    edges: Vec<HashMap<[u32; 2], [u32; 2]>>,
}

impl Slots {
    fn allocate(&mut self) -> u32 {
        self.next += 1;
        self.next - 1
    }

    /// Store the layers that were read since the last deformation.
    pub fn sync(&mut self, geometry: &[Geometry]) {
        for g in &geometry[self.vertices.len().min(geometry.len())..] {
            let vertices = g.positions.iter().map(|_| self.allocate()).collect();
            self.vertices.push(vertices);
            let mut edges = HashMap::new();
            for side in g.edges.iter().copied().chain(g.faces.iter().flat_map(|(face, _)| sides(face))) {
                edges.entry(key(side)).or_insert(side);
            }
            self.edges.push(edges);
        }
    }

    /// Whether a copy of a side runs from its second vertex to its first.
    pub fn reversed(&self, index: usize, side: [u32; 2]) -> bool {
        self.edges[index].get(&key(side)).is_some_and(|&ends| ends != side)
    }

    /// Remove faces and store `count` new vertices. The vertices that the
    /// faces leave behind are reused, starting with the last one.
    pub fn replace(&mut self, geometry: &[Geometry], faces: &[(usize, usize)], count: usize) -> Vec<u32> {
        let removed: HashSet<_> = faces.iter().copied().collect();
        let mut kept = HashSet::new();
        for (i, g) in geometry.iter().enumerate() {
            for (f, (face, _)) in g.faces.iter().enumerate() {
                if !removed.contains(&(i, f)) {
                    kept.extend(sides(face).map(|side| (i, key(side))));
                }
            }
        }
        let mut uses = HashMap::<_, usize>::new();
        for (i, edges) in self.edges.iter().enumerate() {
            for v in edges.values().flatten() {
                *uses.entry((i, *v)).or_default() += 1;
            }
        }
        let mut free = Vec::new();
        for &(i, f) in faces {
            for side in sides(&geometry[i].faces[f].0) {
                if kept.contains(&(i, key(side))) {
                    continue;
                }
                for v in self.edges[i].remove(&key(side)).into_iter().flatten() {
                    let left = uses.entry((i, v)).or_default();
                    *left -= 1;
                    if *left == 0 {
                        free.push(self.vertices[i][v as usize]);
                    }
                }
            }
        }
        (0..count).map(|_| free.pop().unwrap_or_else(|| self.allocate())).collect()
    }

    /// The storage slots of vertices that a deformation moves.
    pub fn kept(&self, ids: &[(usize, u32)]) -> Vec<u32> {
        ids.iter().map(|&(i, v)| self.vertices[i][v as usize]).collect()
    }

    /// Follow the vertices and edges that a deformation added. Vertex `v`
    /// copies `ids[v % ids.len()]` and has index `local[v]` in its layer.
    pub fn append(
        &mut self,
        geometry: &[Geometry],
        ids: &[(usize, u32)],
        local: &[u32],
        slots: &[u32],
        edges: &[[u32; 2]],
    ) {
        let layer = |v: usize| ids[v % ids.len()].0;
        for (v, &slot) in slots.iter().enumerate() {
            let i = layer(v);
            // A layer without other faces starts again.
            if local[v] == 0 {
                self.vertices[i].clear();
                self.edges[i].clear();
            }
            self.vertices[i].push(slot);
        }
        debug_assert!(self.vertices.iter().zip(geometry).all(|(v, g)| v.len() == g.positions.len()));
        for &ends in edges {
            let side = ends.map(|v| local[v as usize]);
            self.edges[layer(ends[0] as usize)].insert(key(side), side);
        }
    }
}

#[derive(Default)]
struct Vertex {
    dead: bool,
    /// The vertex that this one was welded into.
    kept: Option<u32>,
    edges: Vec<usize>,
    faces: Vec<usize>,
}

struct Edge {
    dead: bool,
    ends: [u32; 2],
    faces: Vec<usize>,
}

pub(crate) struct Mesh {
    pub positions: Vec<[f32; 3]>,
    /// Oldest first. Rebuilt faces are appended.
    pub faces: Vec<Face>,
    pub uvs: Vec<Vec<[f32; 2]>>,
    pub groups: Vec<usize>,
    pub removed: Vec<bool>,
    /// A face was rebuilt around an inserted vertex.
    pub split: bool,
    /// A face with more than four corners was split or collapsed. The loader's
    /// rule for those is not known.
    pub polygon: bool,
    /// Set before the first weld.
    pub slots: Vec<u32>,
    face_edges: Vec<Vec<usize>>,
    vertices: Vec<Vertex>,
    edges: Vec<Edge>,
    // A weld sorts the ends of every edge by slot. Only new and moved
    // edges need it.
    unsorted: Vec<usize>,
}

impl Mesh {
    pub fn new(
        positions: Vec<[f32; 3]>,
        faces: Vec<Face>,
        uvs: Vec<Vec<[f32; 2]>>,
        groups: Vec<usize>,
        reversed: impl Fn([u32; 2]) -> bool,
    ) -> Self {
        let vertices = positions.iter().map(|_| Vertex::default()).collect();
        let mut mesh = Self {
            positions,
            uvs,
            groups,
            removed: vec![false; faces.len()],
            face_edges: Vec::new(),
            vertices,
            edges: Vec::new(),
            unsorted: Vec::new(),
            faces,
            split: false,
            polygon: false,
            slots: Vec::new(),
        };
        for f in 0..mesh.faces.len() {
            mesh.link_face(f, &mut Vec::new());
        }
        for edge in &mut mesh.edges {
            if reversed(edge.ends) {
                edge.ends.reverse();
            }
        }
        mesh
    }

    /// The positions and the remaining faces with their UVs and groups.
    #[allow(clippy::type_complexity)]
    pub fn finish(mut self) -> (Vec<[f32; 3]>, Vec<Face>, Vec<Vec<[f32; 2]>>, Vec<usize>) {
        discard_marked(&mut self.faces, &self.removed);
        discard_marked(&mut self.uvs, &self.removed);
        discard_marked(&mut self.groups, &self.removed);
        (self.positions, self.faces, self.uvs, self.groups)
    }

    /// The vertex that `v` is now part of.
    pub fn survivor(&self, mut v: u32) -> u32 {
        while let Some(kept) = self.vertices[v as usize].kept {
            v = kept;
        }
        v
    }

    /// The ends of every edge, unless the cleanup removed a vertex.
    pub fn untouched(&self) -> Option<Vec<[u32; 2]>> {
        self.vertices
            .iter()
            .all(|v| !v.dead)
            .then(|| self.edges.iter().filter(|e| !e.dead).map(|e| e.ends).collect())
    }

    /// The vertices and edges of some faces in first visit order.
    pub fn parts(&self, faces: impl Iterator<Item = usize>) -> (Vec<u32>, Vec<usize>) {
        let (mut vertices, mut edges) = (Vec::new(), Vec::new());
        let mut seen = HashSet::new();
        let mut seen_edges = HashSet::new();
        for f in faces.filter(|&f| !self.removed[f]) {
            vertices.extend(self.faces[f].0.iter().copied().filter(|&v| seen.insert(v)));
            edges.extend(self.face_edges[f].iter().copied().filter(|&e| seen_edges.insert(e)));
        }
        (vertices, edges)
    }

    fn new_edge(&mut self, a: u32, b: u32) -> usize {
        let e = self.edges.len();
        self.edges.push(Edge { dead: false, ends: [a, b], faces: Vec::new() });
        self.vertices[a as usize].edges.push(e);
        self.vertices[b as usize].edges.push(e);
        self.unsorted.push(e);
        e
    }

    fn edge_between(&mut self, a: u32, b: u32, created: &mut Vec<usize>) -> usize {
        let found = self.vertices[a as usize].edges.iter().copied().find(|&e| {
            let ends = self.edges[e].ends;
            ends == [a, b] || ends == [b, a]
        });
        found.unwrap_or_else(|| {
            let e = self.new_edge(a, b);
            created.push(e);
            e
        })
    }

    fn link_face(&mut self, f: usize, created: &mut Vec<usize>) {
        let face = self.faces[f].0.clone();
        let edges: Vec<_> = (0..face.len())
            .map(|i| self.edge_between(face[i], face[(i + 1) % face.len()], created))
            .collect();
        for &e in &edges {
            self.edges[e].faces.push(f);
        }
        self.face_edges.push(edges);
        for v in face {
            let faces = &mut self.vertices[v as usize].faces;
            if !faces.contains(&f) {
                faces.push(f);
            }
        }
    }

    fn remove_face(&mut self, f: usize) {
        if std::mem::replace(&mut self.removed[f], true) {
            return;
        }
        for &v in &self.faces[f].0 {
            remove(&mut self.vertices[v as usize].faces, f);
        }
        for &e in &self.face_edges[f] {
            remove(&mut self.edges[e].faces, f);
        }
    }

    fn remove_edge(&mut self, e: usize) {
        for v in self.edges[e].ends {
            let vertex = &mut self.vertices[v as usize];
            remove(&mut vertex.edges, e);
            vertex.dead |= vertex.edges.is_empty() && vertex.faces.is_empty();
        }
        while let Some(&f) = self.edges[e].faces.first() {
            self.remove_face(f);
        }
        self.edges[e].dead = true;
    }

    /// Remove faces and any edge that no longer belongs to a face.
    pub fn discard(&mut self, faces: &[usize]) {
        let (_, edges) = self.parts(faces.iter().copied());
        for &f in faces {
            self.remove_face(f);
        }
        for e in edges {
            if !self.edges[e].dead && self.edges[e].faces.is_empty() {
                self.remove_edge(e);
            }
        }
    }

    fn near(&self, a: u32, b: u32) -> bool {
        let (a, b) = (self.positions[a as usize], self.positions[b as usize]);
        (0..3).all(|i| near(a[i], b[i]))
    }

    fn weld_into(&mut self, keep: u32, drop: u32) {
        if keep == drop {
            return;
        }
        for f in std::mem::take(&mut self.vertices[drop as usize].faces) {
            if let Some(v) = self.faces[f].0.iter_mut().find(|v| **v == drop) {
                *v = keep;
            }
            let faces = &mut self.vertices[keep as usize].faces;
            if !faces.contains(&f) {
                faces.push(f);
            }
        }
        // The loader scans its edge list, which starts with the newest edge.
        let mut moved = std::mem::take(&mut self.vertices[drop as usize].edges);
        moved.sort_unstable_by(|a, b| b.cmp(a));
        for e in moved {
            if let Some(v) = self.edges[e].ends.iter_mut().find(|v| **v == drop) {
                *v = keep;
                self.vertices[keep as usize].edges.push(e);
                self.unsorted.push(e);
            }
        }
        self.vertices[drop as usize].dead = true;
        self.vertices[drop as usize].kept = Some(keep);

        let mut i = 0;
        while let Some(&f) = self.vertices[keep as usize].faces.get(i) {
            let face = &self.faces[f].0;
            if !(1..face.len()).any(|j| face[..j].contains(&face[j])) {
                i += 1;
            } else if face.len() == 3 {
                self.remove_face(f);
            } else {
                self.collapse_quad(f, keep);
                i += 1;
            }
        }

        let mut i = 0;
        while let Some(&e) = self.vertices[keep as usize].edges.get(i) {
            if self.edges[e].ends == [keep; 2] {
                self.remove_edge(e);
            } else {
                i += 1;
            }
        }
        let mut i = 0;
        while let Some(&e) = self.vertices[keep as usize].edges.get(i) {
            i += 1;
            let [a, b] = self.edges[e].ends;
            let mut j = i;
            while let Some(&other) = self.vertices[keep as usize].edges.get(j) {
                let ends = self.edges[other].ends;
                if ends != [a, b] && ends != [b, a] {
                    j += 1;
                    continue;
                }
                for f in std::mem::take(&mut self.edges[other].faces) {
                    if let Some(side) = self.face_edges[f].iter_mut().find(|s| **s == other) {
                        *side = e;
                    }
                    self.edges[e].faces.push(f);
                }
                self.remove_edge(other);
            }
        }
        for e in self.unsorted.drain(..) {
            self.edges[e].ends.sort_unstable_by_key(|&v| self.slots[v as usize]);
        }
    }

    // A quad with two equal corners becomes a triangle. If the corners were
    // neighbors, the edge between them is empty and is removed with its faces.
    fn collapse_quad(&mut self, f: usize, keep: u32) {
        self.polygon |= self.faces[f].0.len() > 4;
        let corner = self.faces[f].0.iter().position(|&v| v == keep).unwrap_or_default();
        self.faces[f].0.remove(corner);
        self.uvs[f].remove(corner);
        if self.face_edges[f].iter().any(|&e| {
            let [a, b] = self.edges[e].ends.map(|v| self.positions[v as usize]);
            length(difference(b, a)) == 0.0
        }) {
            return;
        }
        let mut unique: Vec<[u32; 2]> = Vec::new();
        for e in std::mem::take(&mut self.face_edges[f]) {
            let [a, b] = self.edges[e].ends;
            if unique.contains(&[a, b]) || unique.contains(&[b, a]) {
                remove(&mut self.edges[e].faces, f);
                if self.edges[e].faces.is_empty() {
                    self.remove_edge(e);
                }
            } else {
                unique.push([a, b]);
                self.face_edges[f].push(e);
            }
        }
        // The corner with the most edges is opposite the missing one.
        let face = self.faces[f].0.clone();
        let mut best = (0, None);
        for (i, v) in face.iter().enumerate() {
            let count = unique.iter().flatten().filter(|end| *end == v).count();
            if count > best.0 {
                best = (count, Some(i));
            }
        }
        if let Some(i) = best.1 {
            let e = self.edge_between(face[(i + 1) % 3], face[(i + 2) % 3], &mut Vec::new());
            self.face_edges[f].push(e);
            self.edges[e].faces.push(f);
        }
    }

    /// Weld each vertex with the later ones within the collision distance.
    pub fn weld(&mut self, vertices: &[u32]) {
        let mut points: Vec<_> =
            vertices.iter().copied().filter(|&v| !self.vertices[v as usize].dead).collect();
        let mut i = 0;
        while i < points.len() {
            let mut j = i + 1;
            while j < points.len() {
                let d = difference(self.positions[points[i] as usize], self.positions[points[j] as usize]);
                if (d[1] * d[1] + d[0] * d[0]) + d[2] * d[2] < EPS {
                    self.weld_into(points[i], points[j]);
                    points.swap_remove(j);
                } else {
                    j += 1;
                }
            }
            i += 1;
        }
    }

    /// Weld each vertex with equal edge ends and split the edges it lies on.
    /// New edges are appended to the list.
    pub fn insert(&mut self, vertices: &[u32], edges: &mut Vec<usize>) {
        for &v in vertices {
            if self.vertices[v as usize].dead {
                continue;
            }
            let mut hits = Vec::new();
            for &e in edges.iter() {
                let [a, b] = self.edges[e].ends;
                if self.edges[e].dead || a == v || b == v {
                    continue;
                }
                if self.near(a, v) {
                    self.weld_into(v, a);
                } else if self.near(b, v) {
                    self.weld_into(v, b);
                } else if on_edge(
                    self.positions[v as usize],
                    self.positions[a as usize],
                    self.positions[b as usize],
                ) {
                    hits.push(e);
                }
            }
            let mut inserted = Vec::new();
            for e in hits {
                remove(edges, e);
                if !self.edges[e].dead {
                    inserted.push(self.split_edge(e, v, edges));
                }
            }
            for other in inserted {
                if !self.vertices[v as usize].dead && !self.vertices[other as usize].dead {
                    self.weld_into(v, other);
                }
            }
        }
    }

    // Rebuild every face on the edge around a new vertex at the position of
    // `at`. The new vertex is welded separately once all edges are split.
    fn split_edge(&mut self, e: usize, at: u32, created: &mut Vec<usize>) -> u32 {
        let new = self.positions.len() as u32;
        self.positions.push(self.positions[at as usize]);
        self.vertices.push(Vertex::default());
        // It is welded before its slot can matter.
        self.slots.push(u32::MAX);
        self.split = true;
        let [a, b] = self.edges[e].ends;
        for end in [a, b] {
            let half = self.new_edge(end, new);
            created.push(half);
        }
        while let Some(&f) = self.edges[e].faces.first() {
            let (face, material) = self.faces[f].clone();
            let n = face.len();
            self.polygon |= n > 4;
            let start = (0..n)
                .find(|&i| {
                    let side = [face[i], face[(i + 1) % n]];
                    side == [a, b] || side == [b, a]
                })
                .unwrap_or_default();
            // Walk from the far end of the split side back to its start.
            let corner = |i: usize| (start + 1 + i) % n;
            let p = |i: usize| self.positions[face[corner(i)] as usize];
            let middle = self.positions[at as usize];
            let t = length(difference(middle, p(n - 1))) / length(difference(p(0), p(n - 1)));
            let uv = |i: usize| self.uvs[f].get(corner(i)).copied().unwrap_or_default();
            let (from, to) = (uv(n - 1), uv(0));
            let middle = std::array::from_fn(|i| from[i] + t * (to[i] - from[i]));
            let triangle = (vec![face[corner(0)], face[corner(1)], new], vec![uv(0), uv(1), middle]);
            let rest = (
                (1..n).map(|i| face[corner(i)]).chain([new]).collect(),
                (1..n).map(uv).chain([middle]).collect(),
            );
            for (face, uv) in [triangle, rest] {
                self.faces.push((face, material));
                self.uvs.push(uv);
                self.groups.push(self.groups[f]);
                self.removed.push(false);
                self.link_face(self.faces.len() - 1, created);
            }
            self.remove_face(f);
        }
        self.remove_edge(e);
        new
    }
}

fn remove(list: &mut Vec<usize>, value: usize) {
    if let Some(i) = list.iter().position(|&v| v == value) {
        list.remove(i);
    }
}
