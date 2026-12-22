//! Some KOSCAD hatches reference the original, untrimmed outline arcs.
//! Use only points on both bounded curves. A gap is never extrapolated.
use super::{has_area, Edge, Segment, EPS};
use crate::drawing::math::near;

#[derive(Clone, Copy)]
struct Joint {
    other: usize,
    t: f64,
}

fn connect(links: &mut [Vec<Joint>], i: usize, a: f64, j: usize, b: f64) -> Option<()> {
    for (index, t, other) in [(i, a, j), (j, b, i)] {
        let list = &mut links[index];
        if list.len() >= 2
            || list
                .iter()
                .any(|p| p.other == other || (p.t - t).abs() < EPS)
        {
            return None;
        }
        list.push(Joint { other, t });
    }
    Some(())
}

fn parameter(edge: Edge, point: [f64; 2]) -> Option<f64> {
    // Prefer the exact endpoints at tangencies and at the angular seam.
    for t in [0., 1.] {
        if near(point, edge.point(t)) {
            return Some(t);
        }
    }
    edge.param(point).filter(|&t| near(point, edge.point(t)))
}

fn joints(edges: &[Edge]) -> Option<Vec<Vec<Joint>>> {
    let n = edges.len();
    let mut links = vec![vec![]; n];
    for (i, &edge) in edges.iter().enumerate() {
        for (j, &other) in edges.iter().enumerate().skip(i + 1) {
            for t in [0., 1.] {
                if let Some(u) = parameter(other, edge.point(t)) {
                    connect(&mut links, i, t, j, u)?;
                }
                if let Some(u) = parameter(edge, other.point(t)) {
                    // Endpoint-to-endpoint contacts were counted above.
                    if u != 0. && u != 1. {
                        connect(&mut links, j, t, i, u)?;
                    }
                }
            }
        }
    }
    // A single remaining pair can still meet strictly inside both
    // curves. Accept it only when there is one actual intersection.
    let dangling: Vec<_> = (0..n).filter(|&i| links[i].len() != 2).collect();
    if !dangling.is_empty() {
        let &[i, j] = dangling.as_slice() else {
            return None;
        };
        let mut roots = vec![];
        edges[i].cuts(edges[j], &mut roots);
        roots.sort_by(f64::total_cmp);
        roots.dedup_by(|a, b| (*a - *b).abs() < EPS);
        let &[t] = roots.as_slice() else {
            return None;
        };
        let u = parameter(edges[j], edges[i].point(t))?;
        if !(t > 0. && t < 1. && u > 0. && u < 1.) {
            return None;
        }
        connect(&mut links, i, t, j, u)?;
    }
    Some(links)
}

pub(in crate::drawing) fn trimmed_loop(segments: &[Segment]) -> Option<Vec<Segment>> {
    let edges = segments
        .iter()
        .map(|s| Edge::curve(&s.geometry))
        .collect::<Option<Vec<_>>>()?;
    if edges
        .iter()
        .any(|e| e.full() || near(e.point(0.), e.point(1.)))
    {
        return None;
    }
    let links = joints(&edges)?;
    // Walk a single cycle containing every edge, starting in the
    // original direction of the first segment. Never pick a branch.
    let mut result = Vec::with_capacity(edges.len());
    let mut index = 0;
    let mut previous = None;
    let mut trimmed = false;
    loop {
        let &[mut a, mut b] = links[index].as_slice() else {
            return None;
        };
        if previous.map_or(a.t > b.t, |p| a.other != p) {
            std::mem::swap(&mut a, &mut b);
        }
        trimmed |= (a.t - b.t).abs() < 1. - EPS;
        result.push(Segment {
            id: segments[index].id,
            geometry: edges[index].subcurve(a.t, b.t),
        });
        previous = Some(index);
        index = b.other;
        if index == 0 || result.len() == edges.len() {
            break;
        }
    }
    (trimmed && index == 0 && result.len() == edges.len() && has_area(&result)).then_some(result)
}
