//! Normalize redundant KOSCAD fill outlines without changing Part 21 records.

use super::curves::{closed, join_boundary, joined, Curves};
use super::math::*;
use super::{Budget, Geometry, Problem::Invalid, Segment, ShapeResult};
use crate::{Document, Record};

/// Some KOSCAD fills list an edge of a completed loop again, by
/// itself, after all the real boundaries. Match both endpoints using
/// the same tolerance as the joins. Never close a gap by adding an edge.
fn redundant_fill_edge(loops: &[Vec<Segment>]) -> bool {
    let Some((last, rest)) = loops.split_last() else {
        return false;
    };
    let [Segment {
        geometry: Geometry::Line { start, end },
        ..
    }] = last.as_slice()
    else {
        return false;
    };
    rest.iter().all(|ring| closed(ring, false))
        && rest.iter().flatten().any(|segment| {
            matches!(segment.geometry, Geometry::Line { start: a, end: b }
                if (joined(a, *start) && joined(b, *end))
                || (joined(b, *start) && joined(a, *end)))
        })
}

fn reversed_edge(a: &Geometry, b: &Geometry) -> bool {
    matching_edge(a, b, true)
}

fn matching_edge(a: &Geometry, b: &Geometry, reverse: bool) -> bool {
    let same = match (a, b) {
        (Geometry::Line { .. }, Geometry::Line { .. }) => true,
        (
            Geometry::Arc {
                center: c,
                sweep: s,
                ..
            },
            Geometry::Arc {
                center: d,
                sweep: t,
                ..
            },
        ) => joined(*c, *d) && (s - if reverse { -*t } else { *t }).abs() < 1e-7,
        _ => false,
    };
    same && [false, true].iter().all(|&end| {
        a.endpoint(end)
            .zip(b.endpoint(end ^ reverse))
            .is_some_and(|(p, q)| joined(p, q))
    })
}

// Outlined letters sometimes repeat a closed loop in reverse order,
// mixing edge senses, then retrace a single edge. Match the entire
// sequence and the retraced edge before discarding that pair of loops.
fn redundant_pair(first: &[Segment], copy: &[Segment], tail: &[Segment]) -> bool {
    let n = first.len();
    let [a, b] = tail else { return false };
    if !(3..=128).contains(&n)
        || n != copy.len()
        || !closed(first, false)
        || closed(copy, false)
        || !matches!(a.geometry, Geometry::Line { .. })
        || !reversed_edge(&a.geometry, &b.geometry)
    {
        return false;
    }
    let includes =
        |lhs: &Geometry, rhs: &Geometry| matching_edge(lhs, rhs, false) || reversed_edge(lhs, rhs);
    first.iter().any(|s| includes(&s.geometry, &a.geometry))
        && (0..n).any(|start| {
            copy.iter().enumerate().all(|(i, segment)| {
                includes(&first[(start + n - i) % n].geometry, &segment.geometry)
            })
        })
}

// A KOSCAD arrow can list both its shaft and the complete arrow in the
// same fill. They share every shaft edge except one straight chord, in
// reverse order. An even-odd fill would erase the entire shaft. Require
// the replacement to lie on the exterior side of that chord.
fn extended_outline(inner: &[Segment], outer: &[Segment]) -> bool {
    let n = inner.len();
    if n < 3 || n >= outer.len() {
        return false;
    }
    let mut area = 0.;
    let Some(origin) = inner[0].geometry.endpoint(false) else {
        return false;
    };
    for edge in inner {
        let g = &edge.geometry;
        let (Some(a), Some(b)) = (g.endpoint(false), g.endpoint(true)) else {
            return false;
        };
        area += det(sub(a, origin), sub(b, origin));
        if let Geometry::Arc { radius, sweep, .. } = g {
            area += radius * radius * (sweep - sweep.sin());
        }
    }
    if !area.is_finite() || area == 0. {
        return false;
    }
    for (i, chord) in inner.iter().enumerate() {
        let Geometry::Line { start, end } = chord.geometry else {
            continue;
        };
        let Some(direction) = unit(sub(end, start)) else {
            continue;
        };
        for j in 0..outer.len() {
            let at = |k: usize| &outer[(j + k) % outer.len()].geometry;
            if !(0..n - 1).all(|k| reversed_edge(&inner[(i + n - 1 - k) % n].geometry, at(k))) {
                continue;
            }
            let mut exterior = false;
            if (n - 1..outer.len()).all(|k| {
                let Geometry::Line { end: p, .. } = at(k) else {
                    return false;
                };
                let side = det(direction, sub(*p, start)) * area.signum();
                exterior |= side < -1e-7;
                side <= 1e-7
            }) && exterior
            {
                return true;
            }
        }
    }
    false
}

fn normalize(loops: &mut Vec<Vec<Segment>>, budget: &mut Budget) -> ShapeResult<bool> {
    // Incomplete fills are uncommon. Keep all pairwise matching bounded.
    let total: usize = loops.iter().map(Vec::len).sum();
    if total > 512 {
        return Ok(false);
    }
    budget.charge(total * total)?;
    if !redundant_fill_edge(loops) {
        let mut keep = vec![true; loops.len()];
        let mut i = 0;
        while i < loops.len() {
            if !closed(&loops[i], false) {
                return Ok(false);
            }
            if i + 2 < loops.len() && redundant_pair(&loops[i], &loops[i + 1], &loops[i + 2]) {
                keep[i + 1..=i + 2].fill(false);
                i += 3;
            } else {
                i += 1;
            }
        }
        let count = loops.len();
        let mut keep = keep.into_iter();
        loops.retain(|_| keep.next().unwrap_or(true));
        budget.closures += count - loops.len();
        return Ok(count > loops.len());
    }
    let count = loops.len();
    loops.pop();
    // Bound the additional pairwise search on ambiguous multi-loop fills.
    if loops.iter().map(Vec::len).sum::<usize>() <= 128 {
        for i in (0..loops.len()).rev() {
            if loops.iter().any(|other| extended_outline(&loops[i], other)) {
                loops.remove(i);
            }
        }
    }
    budget.closures += count - loops.len();
    Ok(true)
}

/// In a continuous loop of fitted splines the independent fits may
/// disagree at a join. Bound the error relative to the control rectangle,
/// separately from the ordinary line and arc join tolerance.
fn join_fitted_loop(doc: &Document, id: u64, edges: &mut [Segment]) -> bool {
    let Some(members) = doc.record(id, "COMPOSITE_CURVE").and_then(|r| r.list(1)) else {
        return false;
    };
    if edges.len() < 2
        || members.len() != edges.len()
        || !members.iter().all(|v| {
            v.reference()
                .and_then(|i| doc.record(i, "COMPOSITE_CURVE_SEGMENT"))
                .and_then(|s| s.string(0))
                == Some("CONTINUOUS")
        })
    {
        return false;
    }
    let mut low = [f64::INFINITY; 2];
    let mut high = [f64::NEG_INFINITY; 2];
    for edge in edges.iter() {
        let Geometry::Bezier {
            degree,
            control_points,
        } = &edge.geometry
        else {
            return false;
        };
        if control_points.len() <= *degree + 1 {
            return false;
        }
        for point in control_points {
            for axis in 0..2 {
                low[axis] = low[axis].min(point[axis]);
                high[axis] = high[axis].max(point[axis]);
            }
        }
    }
    let tolerance = length(sub(high, low)) * 1e-6;
    if !tolerance.is_finite() {
        return false;
    }
    let mut joins = vec![];
    for (i, s) in edges.iter().enumerate() {
        let Some((a, b)) = s
            .geometry
            .endpoint(true)
            .zip(edges[(i + 1) % edges.len()].geometry.endpoint(false))
        else {
            return false;
        };
        if length(sub(a, b)) > tolerance {
            return false;
        }
        joins.push(add(mul(a, 0.5), mul(b, 0.5)));
    }
    for (i, s) in edges.iter_mut().enumerate() {
        if let Geometry::Bezier { control_points, .. } = &mut s.geometry {
            control_points[0] = joins[(i + joins.len() - 1) % joins.len()];
            *control_points.last_mut().unwrap() = joins[i];
        }
    }
    true
}

pub(super) struct Boundaries {
    pub loops: Vec<Vec<Segment>>,
    pub closed: bool,
    pub reordered: usize,
    pub trimmed: bool,
    pub fitted: bool,
}

pub(super) fn boundaries(
    doc: &Document,
    fill: &Record,
    transform: Transform,
    hatch: bool,
    budget: &mut Budget,
) -> ShapeResult<Boundaries> {
    let mut result = Boundaries {
        loops: vec![],
        closed: true,
        reordered: 0,
        trimmed: false,
        fitted: false,
    };
    for value in fill.list(1).ok_or(Invalid("Missing fill boundaries"))? {
        let id = value.reference().ok_or(Invalid("Invalid fill boundary"))?;
        let mut segments = Curves {
            partial: None,
            doc,
            transform,
            budget,
        }
        .collect(id)?;
        let (mut ok, mut reordered) = join_boundary(&mut segments);
        let n = segments.len();
        if !ok && hatch && (3..=128).contains(&n) {
            budget.charge(n * n)?;
            if let Some(mut trimmed) = super::clip::hatch::trimmed_loop(&segments) {
                if join_boundary(&mut trimmed).0 {
                    result.trimmed = true;
                    segments = trimmed;
                    ok = true;
                    reordered = true;
                }
            }
        }
        if !ok && join_fitted_loop(doc, id, &mut segments) {
            result.fitted = true;
            ok = true;
        }
        result.closed &= ok;
        result.reordered += usize::from(reordered);
        result.loops.push(segments);
    }
    if result.loops.is_empty() {
        return Err(Invalid("Empty fill"));
    }
    if !result.closed {
        result.closed = normalize(&mut result.loops, budget)?;
    }
    Ok(result)
}
