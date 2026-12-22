use std::f64::consts::TAU;

use super::math::*;
use super::{Budget, Geometry, Problem, Segment, ShapeResult, MAX_DEPTH};
use crate::{Document, Record, Value};
use Problem::{Invalid, Unsupported};

pub(super) struct Curves<'a> {
    pub doc: &'a Document,
    pub transform: Transform,
    pub budget: &'a mut Budget,
    pub partial: Option<&'a mut Vec<(u64, Problem)>>,
}

impl Curves<'_> {
    pub fn collect(&mut self, id: u64) -> ShapeResult<Vec<Segment>> {
        let mut segments = Vec::new();
        self.visit(id, false, &mut vec![], &mut segments)?;
        Ok(segments)
    }

    fn visit(
        &mut self,
        id: u64,
        reverse: bool,
        chain: &mut Vec<u64>,
        segments: &mut Vec<Segment>,
    ) -> ShapeResult<()> {
        self.budget.charge(1)?;
        if chain.contains(&id) {
            return Err(Problem::Cycle);
        }
        if chain.len() >= MAX_DEPTH {
            return Err(Problem::Limit);
        }
        let entity = self.doc.entity(id).ok_or(Invalid("Missing curve"))?;
        if let Some(composite) = entity.record("COMPOSITE_CURVE") {
            let children = composite
                .list(1)
                .filter(|x| !x.is_empty())
                .ok_or(Invalid("Empty composite curve"))?;
            chain.push(id);
            let start = segments.len();
            let mut simple = true;
            for i in 0..children.len() {
                let at = if reverse { children.len() - i - 1 } else { i };
                let segment = children[at]
                    .reference()
                    .and_then(|j| self.doc.record(j, "COMPOSITE_CURVE_SEGMENT"))
                    .ok_or(Invalid("Missing composite segment"))?;
                let parent = segment.id(2).ok_or(Invalid("Missing segment parent"))?;
                let invert = match segment.string(1) {
                    Some("T") => false,
                    Some("F") => true,
                    _ => return Err(Invalid("Missing segment sense")),
                };
                let depth = chain.len();
                let before = segments.len();
                if let Err(e) = self.visit(parent, reverse ^ invert, chain, segments) {
                    chain.truncate(depth);
                    if let Some(partial) = &mut self.partial {
                        if matches!(e, Problem::Limit) || partial.len() >= 4096 {
                            return Err(Problem::Limit);
                        }
                        partial.push((parent, e));
                    } else {
                        return Err(e);
                    }
                }
                simple &= segments.len() == before + 1;
            }
            chain.pop();
            // Some KOSCAD composites repeat the first segment id to mark
            // closure. Only suppress the extra non-closed edge when the
            // entire prefix already joins in one of the two stored orders.
            // The original references remain available on the STEP entity.
            if simple
                && children.len() >= 3
                && children[0].reference() == children[children.len() - 1].reference()
            {
                let prefix = &segments[start..segments.len() - 1];
                let first = &prefix[0].geometry;
                if first
                    .endpoint(false)
                    .zip(first.endpoint(true))
                    .is_some_and(|(a, b)| !near(a, b))
                    && (closed(prefix, false) || closed(prefix, true))
                {
                    segments.pop();
                    self.budget.closures += 1;
                }
            }
            return Ok(());
        }
        self.budget.emit()?;
        let geometry = if let Some(r) = entity.record("POLYLINE") {
            let points = self.points(r, 1, reverse)?;
            if points.len() == 2 {
                Geometry::Line {
                    start: points[0],
                    end: points[1],
                }
            } else {
                let closed = near(points[0], *points.last().unwrap());
                // Keep the closing vertex in the document and the drawing.
                Geometry::Polyline { points, closed }
            }
        } else if let Some(r) = entity.record("BEZIER_CURVE") {
            let degree = r
                .number(1)
                .filter(|d| d.fract() == 0. && (1.0..=64.).contains(d))
                .ok_or(Invalid("Invalid Bezier degree"))? as usize;
            let control_points = self.points(r, 2, reverse)?;
            if control_points.len() <= degree {
                return Err(Invalid("Insufficient Bezier control points"));
            }
            Geometry::Bezier {
                degree,
                control_points,
            }
        } else if let Some(trim) = entity.record("TRIMMED_CURVE") {
            let basis = trim.id(1).ok_or(Invalid("Missing trim basis"))?;
            if let Some(line) = self.doc.record(basis, "LINE") {
                self.trim_line(line, trim, reverse)?
            } else {
                self.conic(basis, Some(trim), reverse)?
            }
        } else if entity.record("CIRCLE").is_some() || entity.record("ELLIPSE").is_some() {
            self.conic(id, None, reverse)?
        } else if entity.record("LINE").is_some() {
            return Err(Unsupported("Unbounded LINE needs a trim interval"));
        } else {
            return Err(Unsupported("Unsupported drawing item or curve type"));
        };
        segments.push(Segment { id, geometry });
        Ok(())
    }

    fn points(&mut self, r: &Record, n: usize, reverse: bool) -> ShapeResult<Vec<Point>> {
        let values = r
            .list(n)
            .filter(|v| v.len() >= 2)
            .ok_or(Invalid("Expected at least two points"))?;
        self.budget.charge(values.len())?;
        let mut points = Vec::with_capacity(values.len());
        for v in values {
            let p = v
                .reference()
                .and_then(|i| self.doc.point(i))
                .ok_or(Invalid("Missing 2D vertex"))?;
            let p = self.transform.point(p);
            if !finite(p) {
                return Err(Invalid("Non-finite vertex"));
            }
            points.push(p);
        }
        if reverse {
            points.reverse();
        }
        Ok(points)
    }

    fn trim_line(&self, line: &Record, trim: &Record, reverse: bool) -> ShapeResult<Geometry> {
        let base = line
            .id(1)
            .and_then(|i| self.doc.point(i))
            .ok_or(Invalid("Missing LINE point"))?;
        let v = line
            .id(2)
            .and_then(|i| self.doc.record(i, "VECTOR"))
            .ok_or(Invalid("Missing LINE vector"))?;
        let direction = v
            .id(1)
            .and_then(|i| self.doc.direction(i))
            .ok_or(Invalid("Invalid LINE direction"))?;
        let delta = mul(
            direction,
            v.number(2).ok_or(Invalid("Missing vector magnitude"))?,
        );
        let at = |i| -> ShapeResult<Point> {
            let point = match self.trim_value(trim, i)? {
                Trim::Parameter(t) => add(base, mul(delta, t)),
                Trim::Position(p) => p,
            };
            let placed = self.transform.point(point);
            finite(placed)
                .then_some(placed)
                .ok_or(Invalid("Non-finite endpoint"))
        };
        let (start, end) = if reverse {
            (at(3)?, at(2)?)
        } else {
            (at(2)?, at(3)?)
        };
        Ok(Geometry::Line { start, end })
    }

    fn trim_value(&self, trim: &Record, index: usize) -> ShapeResult<Trim> {
        let values = trim.list(index).ok_or(Invalid("Missing trim endpoint"))?;
        let parameter = values.iter().find_map(Value::number).map(Trim::Parameter);
        let position = values
            .iter()
            .filter_map(Value::reference)
            .find_map(|id| self.doc.point(id))
            .map(Trim::Position);
        let result = if trim.string(5) == Some("CARTESIAN") {
            position.or(parameter)
        } else {
            parameter.or(position)
        };
        result.ok_or(Invalid("Invalid trim endpoint"))
    }

    fn conic(&self, id: u64, trim: Option<&Record>, reverse: bool) -> ShapeResult<Geometry> {
        let conic = self
            .doc
            .record(id, "CIRCLE")
            .or_else(|| self.doc.record(id, "ELLIPSE"))
            .ok_or(Unsupported("Unsupported trim basis"))?;
        let origin = conic
            .id(1)
            .and_then(|i| self.doc.axis(i))
            .ok_or(Invalid("Invalid conic placement"))?;
        let a = conic
            .number(2)
            .filter(|x| *x > 0.)
            .ok_or(Invalid("Invalid conic radius"))?;
        let b = if conic.name == "CIRCLE" {
            a
        } else {
            conic
                .number(3)
                .filter(|x| *x > 0.)
                .ok_or(Invalid("Invalid ellipse radius"))?
        };
        let basis = origin.scale(a, b);
        let (mut start, mut sweep) = if let Some(trim) = trim {
            let at = |index| -> ShapeResult<f64> {
                match self.trim_value(trim, index)? {
                    Trim::Parameter(t) => Ok(t),
                    Trim::Position(p) => {
                        let local = basis.inverse().ok_or(Invalid("Singular conic"))?.point(p);
                        if !finite(local) || length(local) == 0. {
                            return Err(Invalid("Invalid trimming point"));
                        }
                        Ok(angle(local))
                    }
                }
            };
            let first = at(2)?;
            let last = at(3)?;
            let direction = match trim.string(4) {
                Some("T") => 1.,
                Some("F") => -1.,
                _ => return Err(Invalid("Missing trim sense")),
            };
            let delta = last - first;
            if !delta.is_finite() || delta == 0. {
                return Err(Invalid("Degenerate trim interval"));
            }
            // Keep a full turn distinct from a zero-length edge.
            let mut span = (direction * delta).rem_euclid(TAU);
            if delta.abs() >= TAU - 1e-10 && (span.min((TAU - span).abs()) < 1e-10) {
                span = TAU;
            }
            (first, direction * span)
        } else {
            (0., TAU)
        };
        if reverse {
            start += sweep;
            sweep = -sweep;
        }
        placed_conic(basis.then(self.transform), start, sweep, trim.is_none())
    }
}

/// Preserve a conic through a similarity, non-uniform scale or reflection.
pub(super) fn placed_conic(
    mapped: Transform,
    start: f64,
    mut sweep: f64,
    full: bool,
) -> ShapeResult<Geometry> {
    let (x, y) = (mapped.x(), mapped.y());
    let (rx, ry) = (length(x), length(y));
    let center = mapped.origin();
    if !mapped.is_finite() || !rx.is_finite() || !ry.is_finite() || rx == 0. || ry == 0. {
        return Err(Invalid("Degenerate transformed conic"));
    }
    let (ux, uy) = (unit(x).unwrap(), unit(y).unwrap());
    if (rx - ry).abs() <= rx.max(ry) * 1e-9 && (ux[0] * uy[0] + ux[1] * uy[1]).abs() <= 1e-9 {
        if full {
            return Ok(Geometry::Circle { center, radius: rx });
        }
        let start_angle = angle(add(mul(ux, start.cos()), mul(uy, start.sin()))).rem_euclid(TAU);
        if det(ux, uy) < 0. {
            sweep = -sweep;
        }
        Ok(Geometry::Arc {
            center,
            radius: rx,
            start_angle,
            sweep,
        })
    } else {
        Ok(Geometry::Ellipse {
            center,
            axis_x: x,
            axis_y: y,
            start_param: start,
            sweep,
        })
    }
}

enum Trim {
    Parameter(f64),
    Position(Point),
}

impl Geometry {
    pub(super) fn endpoint(&self, end: bool) -> Option<Point> {
        Some(match self {
            Self::Line { start, end: last } => {
                if end {
                    *last
                } else {
                    *start
                }
            }
            Self::Polyline { points, .. }
            | Self::Bezier {
                control_points: points,
                ..
            } => {
                if end {
                    *points.last()?
                } else {
                    *points.first()?
                }
            }
            Self::Circle { center, radius } => add(*center, [*radius, 0.]),
            Self::Arc {
                center,
                radius,
                start_angle,
                sweep,
            } => {
                let t = start_angle + if end { *sweep } else { 0. };
                add(*center, mul([t.cos(), t.sin()], *radius))
            }
            Self::Ellipse {
                center,
                axis_x,
                axis_y,
                start_param,
                sweep,
            } => {
                let t = start_param + if end { *sweep } else { 0. };
                add(*center, add(mul(*axis_x, t.cos()), mul(*axis_y, t.sin())))
            }
            _ => return None,
        })
    }
}

pub(super) fn joined(a: Point, b: Point) -> bool {
    length(sub(a, b)) <= 1e-7 + 1e-13 * length(a).max(length(b))
}

// Some files give every segment a reversed sense, then enumerate the
// segments backwards around a boundary. Retain the specified directions,
// and change order only if the whole loop joins without adding any edge.
pub(super) fn closed(segments: &[Segment], reversed: bool) -> bool {
    !segments.is_empty()
        && (0..segments.len()).all(|i| {
            let first = segments[i].geometry.endpoint(!reversed);
            let next = segments[(i + 1) % segments.len()]
                .geometry
                .endpoint(reversed);
            first.zip(next).is_some_and(|(a, b)| joined(a, b))
        })
}

pub(super) fn join_boundary(segments: &mut [Segment]) -> (bool, bool) {
    if closed(segments, false) {
        return (true, false);
    }
    if closed(segments, true) {
        segments.reverse();
        return (true, true);
    }
    (false, false)
}

/// KOSCAD 1.1 uses a repeated first reference as a closure marker. In
/// some all-reversed polylines the last edge is a zero-length placeholder
/// at its predecessor. Require the named width pairs to confirm the edge
/// count and check *every* other join before inferring the missing end.
pub(super) fn closing_edge(
    doc: &Document,
    target_id: u64,
    edges: &mut Vec<Segment>,
    widths: &[[f64; 2]],
) -> Option<u64> {
    let n = edges.len().checked_sub(1)?;
    if doc.info.version.as_deref() != Some("1.1")
        || n < 3
        || widths.len() != n
        || !widths.iter().flatten().all(|&v| v == widths[0][0])
    {
        return None;
    }
    let segments = doc.record(target_id, "COMPOSITE_CURVE")?.list(1)?;
    if segments.len() != edges.len()
        || segments[0].reference()? != segments[n].reference()?
        || edges[0].id != edges[n].id
    {
        return None;
    }
    let Geometry::Line { start, end } = edges[n - 1].geometry else {
        return None;
    };
    let other = edges[0].geometry.endpoint(true)?;
    if start != end || joined(other, start) {
        return None;
    }
    for (i, segment) in segments[..n].iter().enumerate() {
        let member = doc.record(segment.reference()?, "COMPOSITE_CURVE_SEGMENT")?;
        if member.string(1)? != "F" || member.id(2)? != edges[i].id {
            return None;
        }
        if i > 0
            && !joined(
                edges[i - 1].geometry.endpoint(false)?,
                edges[i].geometry.endpoint(true)?,
            )
        {
            return None;
        }
    }
    edges.pop();
    let closing = edges.last_mut()?;
    closing.geometry = Geometry::Line { start: other, end };
    Some(closing.id)
}
