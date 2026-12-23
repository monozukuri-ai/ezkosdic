//! Camera masks operate on placed geometry, never on reusable definitions.
//! A viewport is the intersection of the enabled rectangle and optional
//! shape. Cut curves retain their original analytic representation.
mod edge;
mod fill;
pub(super) mod hatch;
mod outline;
mod spline;
mod stroke;

pub(super) use outline::outline_strokes;

use super::math::*;
use super::{Budget, Drawing, Geometry, Item, Problem, Segment, ShapeResult, Text, View};
use crate::Diagnostic;
use edge::Edge;

const EPS: f64 = 1e-12;
fn in_range(t: f64) -> bool {
    (-EPS..=1. + EPS).contains(&t)
}
fn lerp(a: Point, b: Point, t: f64) -> Point {
    if t == 0. {
        a
    } else if t == 1. {
        b
    } else {
        let v = sub(b, a);
        if finite(v) {
            add(a, mul(v, t))
        } else {
            add(mul(a, 1. - t), mul(b, t))
        }
    }
}

struct Mask {
    rings: Vec<Vec<Edge>>,
    tolerance: f64,
}

fn polygon(points: &[Point]) -> Vec<Edge> {
    points
        .iter()
        .copied()
        .zip(points.iter().copied().cycle().skip(1))
        .filter(|(a, b)| a != b)
        .map(|(a, b)| Edge::Line(a, b))
        .collect()
}

fn ring(segments: &[Segment], tol: f64, budget: &mut Budget) -> ShapeResult<(Vec<Edge>, bool)> {
    let mut edges = vec![];
    let mut sampled = false;
    for s in segments {
        match &s.geometry {
            Geometry::Polyline { points, .. } => {
                budget.charge(points.len())?;
                edges.extend(
                    points
                        .windows(2)
                        .filter(|p| p[0] != p[1])
                        .map(|p| Edge::Line(p[0], p[1])),
                );
            }
            Geometry::Bezier {
                control_points,
                degree,
            } => {
                sampled = true;
                let mut points = vec![];
                for span in spline::spans(control_points, *degree, budget)? {
                    spline::flatten(&span, tol, budget, &mut points, 0)?;
                }
                points.push(control_points[control_points.len() - 1]);
                edges.extend(points.windows(2).map(|p| Edge::Line(p[0], p[1])));
            }
            g => edges.push(Edge::curve(g).ok_or(Problem::Invalid("Invalid boundary segment"))?),
        }
    }
    Ok((edges, sampled))
}

/// A single coincident point or a retraced straight line does not
/// enclose a region, even when its first and last vertices coincide.
pub(super) fn has_area(path: &[Segment]) -> bool {
    let Some(origin) = path.first().and_then(|s| s.geometry.endpoint(false)) else {
        return false;
    };
    let mut direction = None;
    let mut non_collinear = |p: &Point| {
        let v = sub(*p, origin);
        let Some(u) = direction else {
            direction = unit(v);
            return false;
        };
        det(u, v).abs() > EPS * length(v)
    };
    path.iter().any(|s| match &s.geometry {
        Geometry::Line { start, end } => non_collinear(start) || non_collinear(end),
        Geometry::Polyline { points, .. } => points.iter().any(&mut non_collinear),
        Geometry::Bezier { control_points, .. } => control_points.iter().any(&mut non_collinear),
        Geometry::Arc { sweep, .. } | Geometry::Ellipse { sweep, .. } => *sweep != 0.,
        Geometry::Circle { .. } => true,
        _ => false,
    })
}

#[derive(PartialEq)]
enum Location {
    Outside,
    Boundary,
    Inside,
}

fn locate(edges: &[Edge], p: Point) -> Location {
    let mut odd = false;
    for e in edges {
        if e.touches(p) {
            return Location::Boundary;
        }
        odd ^= e.crosses(p);
    }
    if odd {
        Location::Inside
    } else {
        Location::Outside
    }
}

fn inside(edges: &[Edge], p: Point) -> bool {
    locate(edges, p) != Location::Outside
}

fn warn(drawing: &mut Drawing, code: &'static str, id: Option<u64>, msg: &str) -> ShapeResult<()> {
    if drawing.diagnostics.len() >= crate::MAX_DIAGNOSTICS {
        return Err(Problem::Limit);
    }
    drawing.diagnostics.push(Diagnostic::new(code, msg, id));
    Ok(())
}

impl Mask {
    fn new(view: &View, tolerance: Option<f64>, budget: &mut Budget) -> ShapeResult<(Self, bool)> {
        let size = view.window.map_or(1., |w| length(sub(w[2], w[0])));
        let tolerance = tolerance.unwrap_or((size * 1e-6).clamp(1e-9, 0.01));
        let mut rings = vec![];
        if let Some(w) = view.window.filter(|_| view.window_clip) {
            rings.push(polygon(&w));
        }
        let mut sampled = false;
        if !view.boundary.is_empty() {
            let (edges, approx) = ring(&view.boundary, tolerance, budget)?;
            if !edges.is_empty() {
                rings.push(edges);
            }
            sampled = approx;
        }
        Ok((Self { rings, tolerance }, sampled))
    }
    fn edges(&self) -> impl Iterator<Item = Edge> + '_ {
        self.rings.iter().flatten().copied()
    }
    fn count(&self) -> usize {
        self.rings.iter().map(Vec::len).sum()
    }
    fn contains(&self, p: Point) -> bool {
        self.rings.iter().all(|edges| inside(edges, p))
    }

    // If a shape has a hole, the whole perimeter of a label or a fill
    // may be visible while a piece of its interior is still clipped.
    fn cuts_interior(&self, subject: &[Edge], budget: &mut Budget) -> ShapeResult<bool> {
        for edge in self.edges() {
            budget.charge(subject.len())?;
            if locate(subject, edge.point(0.)) == Location::Inside {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn intervals(
        &self,
        mut ts: Vec<f64>,
        at: impl Fn(f64) -> Point,
        full: bool,
        budget: &mut Budget,
    ) -> ShapeResult<Vec<(f64, f64)>> {
        ts.retain(|t| *t > EPS && *t < 1. - EPS);
        ts.extend([0., 1.]);
        ts.sort_unstable_by(f64::total_cmp);
        ts.dedup_by(|a, b| (*a - *b).abs() < EPS);
        budget.charge(ts.len().saturating_mul(self.count()))?;
        let mut spans: Vec<(f64, f64)> = vec![];
        for pair in ts.windows(2) {
            let (a, b) = (pair[0], pair[1]);
            let mid = (a + b) / 2.;
            let p = at(mid);
            let mut keep = true;
            for ring in &self.rings {
                keep = match locate(ring, p) {
                    Location::Inside => true,
                    Location::Outside => false,
                    // One point within the boundary tolerance may be a
                    // near miss. Confirm a shared edge on both sides.
                    Location::Boundary => {
                        budget.charge(ring.len().saturating_mul(2))?;
                        inside(ring, at((a + mid) / 2.)) && inside(ring, at((b + mid) / 2.))
                    }
                };
                if !keep {
                    break;
                }
            }
            if keep {
                if let Some(last) = spans.last_mut().filter(|last| last.1 == a) {
                    last.1 = b;
                } else {
                    spans.push((a, b));
                }
            }
        }
        if full && spans.len() > 1 && spans[0].0 == 0. && spans.last().is_some_and(|s| s.1 == 1.) {
            let end = spans.remove(0).1;
            if let Some(last) = spans.last_mut() {
                last.1 += end;
            }
        }
        Ok(spans)
    }

    fn trim(&self, edge: Edge, budget: &mut Budget) -> ShapeResult<Vec<(f64, f64)>> {
        budget.charge(self.count())?;
        let mut ts = vec![];
        for e in self.edges() {
            edge.cuts(e, &mut ts);
        }
        self.intervals(ts, |t| edge.point(t), edge.full(), budget)
    }

    fn polyline(
        &self,
        points: &[Point],
        closed: bool,
        widths: &[[f64; 2]],
        budget: &mut Budget,
    ) -> ShapeResult<Cut> {
        let mut paths: Vec<(Vec<Point>, Vec<[f64; 2]>)> = vec![];
        let mut changed = false;
        for (i, pair) in points.windows(2).enumerate() {
            let edge = Edge::Line(pair[0], pair[1]);
            let spans = self.trim(edge, budget)?;
            changed |= spans != [(0., 1.)];
            for (a, b) in spans {
                let width = widths.get(i).map(|w| trim_width(*w, a, b));
                let (a, b) = (edge.point(a), edge.point(b));
                if let Some((path, w)) = paths
                    .last_mut()
                    .filter(|(path, _)| path.last().is_some_and(|p| near(*p, a)))
                {
                    path.push(b);
                    w.extend(width);
                } else {
                    paths.push((vec![a, b], width.into_iter().collect()));
                }
            }
        }
        if !changed {
            return Ok(Cut::Keep);
        }
        if closed
            && paths.len() > 1
            && paths
                .last()
                .is_some_and(|(p, _)| near(p[p.len() - 1], paths[0].0[0]))
        {
            let (first, widths) = paths.remove(0);
            if let Some((last, w)) = paths.last_mut() {
                last.extend(first.into_iter().skip(1));
                w.extend(widths);
            }
        }
        Ok(Cut::Pieces(
            paths
                .into_iter()
                .map(|(points, widths)| Clipped {
                    geometry: Geometry::Polyline {
                        closed: near(points[0], points[points.len() - 1]),
                        points,
                    },
                    widths,
                })
                .collect(),
            None,
        ))
    }

    fn bezier(&self, ctrl: &[Point], degree: usize, budget: &mut Budget) -> ShapeResult<Cut> {
        let mut pieces = vec![];
        let mut changed = false;
        let spans = spline::spans(ctrl, degree, budget)?;
        for span in &spans {
            let mut ts = vec![];
            for edge in self.edges() {
                spline::cuts(span, edge, &mut ts, budget)?;
            }
            let intervals = self.intervals(ts, |t| spline::point(span, t), false, budget)?;
            changed |= intervals != [(0., 1.)];
            budget.charge(intervals.len().saturating_mul(span.len().pow(2)))?;
            pieces.extend(
                intervals
                    .into_iter()
                    .map(|(a, b)| Clipped::from(spline::piece(span, a, b))),
            );
        }
        let note =
            (spans.len() > 1).then_some("Clamped uniform knots assumed for multi-span curve");
        Ok(if changed {
            Cut::Pieces(pieces, note)
        } else {
            Cut::Keep
        })
    }

    // A label can cover the whole aperture without crossing its boundary.
    // Called only when the perimeter of the text box is completely hidden.
    fn aperture_inside(&self, label: &[Edge], budget: &mut Budget) -> ShapeResult<bool> {
        let [window, shape] = self.rings.as_slice() else {
            budget.charge(self.count().saturating_mul(label.len()))?;
            return Ok(self.edges().any(|e| inside(label, e.point(0.))));
        };
        budget.charge(window.len().saturating_mul(shape.len() + label.len()))?;
        if window.iter().any(|edge| {
            let p = edge.point(0.);
            inside(label, p) && locate(shape, p) == Location::Inside
        }) {
            return Ok(true);
        }
        if window.len() == 4 {
            // Coincident outlines have no vertex strictly inside each other.
            let center = lerp(window[0].point(0.), window[2].point(0.), 0.5);
            if inside(label, center) && locate(shape, center) == Location::Inside {
                return Ok(true);
            }
        }
        // The intersection can be a circular cap with no original vertices.
        let bounds = Mask {
            rings: vec![window.clone()],
            tolerance: self.tolerance,
        };
        for &edge in shape {
            if bounds.trim(edge, budget)?.iter().any(|(a, b)| {
                let p = edge.point((a + b) / 2.);
                inside(label, p) && locate(window, p) == Location::Inside
            }) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn text(&self, text: &Text, budget: &mut Budget) -> ShapeResult<Cut> {
        // Keep the original string for partially visible text. Exact glyph
        // clipping is supplied by SVG clip paths and native DXF viewports.
        let [width, height] = text.extent.unwrap_or_else(|| {
            let n = text.text.chars().count() as f64;
            let gaps = (n - 1.).max(0.) * text.spacing.unwrap_or(0.);
            let cell = text.height * text.width_factor;
            if matches!(text.path.as_str(), "down" | "up") {
                [cell, n * text.height + gaps]
            } else {
                [n * cell + gaps, text.height]
            }
        });
        let align = &text.alignment;
        let x = if align.contains("centre") || align.contains("center") {
            -width / 2.
        } else if align.ends_with("right") {
            -width
        } else {
            0.
        };
        let y = if align.contains("middle") || align.contains("half") {
            -height / 2.
        } else if align.starts_with("top") || align.starts_with("cap") {
            -height
        } else {
            0.
        };
        let u = [text.rotation.cos(), text.rotation.sin()];
        let v = mul(perpendicular(u), if text.mirrored { -1. } else { 1. });
        let frame = Transform::frame(text.insert, u, add(v, mul(u, text.slant.tan())));
        let rect = [
            [x, y],
            [x + width, y],
            [x + width, y + height],
            [x, y + height],
        ]
        .map(|p| frame.point(p));
        let mut complete = true;
        let mut visible = false;
        let edges = polygon(&rect);
        for &e in &edges {
            let spans = self.trim(e, budget)?;
            complete &= spans == [(0., 1.)];
            visible |= !spans.is_empty();
        }
        if complete && !self.cuts_interior(&edges, budget)? {
            return Ok(Cut::Keep);
        }
        Ok(if visible || self.aperture_inside(&edges, budget)? {
            Cut::Text
        } else {
            Cut::Pieces(vec![], None)
        })
    }

    fn cut(&self, item: &Item, budget: &mut Budget) -> ShapeResult<Cut> {
        match &item.geometry {
            Geometry::Point { position } => Ok(if self.contains(*position) {
                Cut::Keep
            } else {
                Cut::Pieces(vec![], None)
            }),
            Geometry::Polyline { points, closed } => {
                self.polyline(points, *closed, &item.source.segment_widths, budget)
            }
            Geometry::Text(t) => self.text(t, budget),
            Geometry::Bezier {
                control_points,
                degree,
            } => self.bezier(control_points, *degree, budget),
            Geometry::Fill { .. } => {
                fill::trim(self, &item.geometry, item.source.entity_id, budget)
            }
            g => {
                let edge = Edge::curve(g).ok_or(Problem::Invalid("Invalid curve"))?;
                let mut spans = self.trim(edge, budget)?;
                let width = item.source.segment_widths.first().copied();
                // Full conics normally merge the two spans at the seam.
                // A taper has different widths there and must stay split.
                if width.is_some_and(|w| w[0] != w[1]) && spans.last().is_some_and(|s| s.1 > 1.) {
                    let (start, end) = spans.pop().unwrap();
                    spans.push((start, 1.));
                    spans.push((0., end - 1.));
                }
                Ok(if spans == [(0., 1.)] {
                    Cut::Keep
                } else {
                    Cut::Pieces(
                        spans
                            .into_iter()
                            .map(|(a, b)| Clipped {
                                geometry: edge.subcurve(a, b),
                                widths: width.map(|w| trim_width(w, a, b)).into_iter().collect(),
                            })
                            .collect(),
                        None,
                    )
                })
            }
        }
    }
}

/// Keep the widths with the edge they describe, including when a single
/// input curve produces disconnected output paths.
struct Clipped {
    geometry: Geometry,
    widths: Vec<[f64; 2]>,
}

impl From<Geometry> for Clipped {
    fn from(geometry: Geometry) -> Self {
        Self {
            geometry,
            widths: vec![],
        }
    }
}

fn trim_width([start, end]: [f64; 2], a: f64, b: f64) -> [f64; 2] {
    if start == end {
        return [start, end];
    }
    [a, b].map(|t| (1. - t) * start + t * end)
}

enum Cut {
    Keep,
    Text,
    Pieces(Vec<Clipped>, Option<&'static str>),
}

/// A DXF viewport can carry a single boundary. Intersect a shaped
/// viewport with its rectangle before deciding how to encode it.
pub(super) fn aperture(
    view: &View,
    budget: &mut Budget,
    tol: Option<f64>,
) -> ShapeResult<(Vec<Vec<Segment>>, bool)> {
    let size = view.window.map_or(1., |w| length(sub(w[2], w[0])));
    let tolerance = tol.unwrap_or((size * 1e-6).clamp(1e-9, 0.01));
    let (mut paths, mut sampled) = if let Some(window) = view.window.filter(|_| view.window_clip) {
        intersect_window(view, window, tolerance, budget)?
    } else {
        (vec![view.boundary.clone()], false)
    };
    // DXF can represent a whole ellipse, circular bulges and line
    // segments directly. Use the same error bound as geometry clipping
    // for the remaining portions of a mixed viewport boundary.
    for path in &mut paths {
        let single = path.len() == 1;
        for segment in path {
            let mut points = vec![];
            match &segment.geometry {
                Geometry::Ellipse { sweep, .. }
                    if !single || sweep.abs() != std::f64::consts::TAU =>
                {
                    Edge::curve(&segment.geometry).unwrap().flatten(
                        tolerance,
                        budget,
                        &mut points,
                    )?;
                }
                Geometry::Bezier {
                    control_points,
                    degree,
                } => {
                    for span in spline::spans(control_points, *degree, budget)? {
                        spline::flatten(&span, tolerance, budget, &mut points, 0)?;
                    }
                }
                _ => continue,
            }
            sampled = true;
            points.push(segment.geometry.endpoint(true).unwrap());
            segment.geometry = Geometry::Polyline {
                points,
                closed: single,
            };
        }
    }
    Ok((paths, sampled))
}

fn intersect_window(
    view: &View,
    window: [Point; 4],
    tolerance: f64,
    budget: &mut Budget,
) -> ShapeResult<(Vec<Vec<Segment>>, bool)> {
    let mask = Mask {
        rings: vec![polygon(&window)],
        tolerance,
    };
    let shape = Geometry::Fill {
        loops: vec![view.boundary.clone()],
        closed: true,
        reordered_loops: 0,
        pattern: None,
        pattern_lines: vec![],
    };
    match fill::trim(&mask, &shape, view.clip_id.unwrap_or(view.id), budget)? {
        Cut::Keep => Ok((vec![view.boundary.clone()], false)),
        Cut::Pieces(mut pieces, note) => match pieces.pop().map(|piece| piece.geometry) {
            Some(Geometry::Fill { loops, .. }) => Ok((loops, note.is_some())),
            _ => Ok((vec![], false)),
        },
        _ => unreachable!(),
    }
}

pub(super) fn apply(
    drawing: &mut Drawing,
    budget: &mut Budget,
    tol: Option<f64>,
    preserve_strokes: bool,
) -> ShapeResult<()> {
    let mut masks = Vec::new();
    for i in 0..drawing.views.len() {
        let view = &drawing.views[i];
        let (mask, sampled) = Mask::new(view, tol, budget)?;
        if sampled {
            warn(
                drawing,
                "sampled-clip",
                view.clip_id,
                "Bezier mask approximated to the paper clipping tolerance",
            )?;
        }
        masks.push(mask);
    }
    let mut filters = vec![None; masks.len()];
    for mut item in std::mem::take(&mut drawing.entities) {
        let mask = item
            .source
            .view_index
            .and_then(|i| masks.get(i).map(|mask| (i, mask)))
            .filter(|(_, mask)| !mask.rings.is_empty());
        let Some((index, mask)) = mask else {
            drawing.entities.push(item);
            continue;
        };
        budget.charge(mask.count())?;
        let id = Some(item.source.entity_id);
        let cut = mask.cut(&item, budget)?;
        let filter = if preserve_strokes {
            mask.stroke_filter(drawing, index, &item, &cut, budget)?
        } else {
            stroke::Filter::None
        };
        if matches!(cut, Cut::Text) || !matches!(filter, stroke::Filter::None) {
            let rings = match &filters[index] {
                Some(rings) => rings,
                None => filters[index].insert(fill::spatial_filter(
                    mask,
                    &drawing.views[index],
                    budget,
                )?),
            };
            budget.charge(rings.iter().map(Vec::len).sum())?;
            if matches!(cut, Cut::Text) {
                item.source.text_clip.clone_from(rings);
            } else if rings.is_empty() {
                warn(
                    drawing,
                    "partial-stroke-clip",
                    id,
                    "No simple spatial filter was available. Clipping the centreline only",
                )?;
            } else {
                item.source.stroke_clip.clone_from(rings);
                if matches!(filter, stroke::Filter::Original) {
                    drawing.clipped_count += 1;
                    drawing.entities.push(item);
                    continue;
                }
            }
        }
        match cut {
            Cut::Keep => {
                if item.source.blanked && !drawing.views[index].boundary.is_empty() {
                    let masks = fill::blanked_interiors(mask, &item, true, budget)?;
                    if !masks.is_empty() {
                        drawing.clipped_count += 1;
                        drawing.entities.extend(masks);
                        // The separate, clipped interiors own the blanking.
                        // The intact outline must not fill across a hole.
                        item.source.blanked = false;
                    }
                }
                drawing.entities.push(item);
            }
            Cut::Text => {
                drawing.clipped_count += 1;
                let message = if item.source.text_clip.is_empty() {
                    "Text intersects a clip edge. No simple spatial filter was available"
                } else {
                    "Text intersects a clip edge. Retaining the text and its clipping polygons"
                };
                warn(drawing, "partial-text-clip", id, message)?;
                drawing.entities.push(item);
            }
            Cut::Pieces(pieces, note) => {
                drawing.clipped_count += 1;
                let backgrounds = fill::blanked_interiors(mask, &item, false, budget)?;
                if backgrounds.is_empty() && pieces.is_empty() {
                    drawing.outside_count += 1;
                }
                drawing.entities.extend(backgrounds);
                if let Some(note) = note {
                    warn(drawing, "clip-approximation", id, note)?;
                    item.source.approximation = Some(note);
                }
                for Clipped { geometry, widths } in pieces {
                    budget.emit()?;
                    // A clipped pen contour is still a fill. Keep the
                    // pair describing the edge that generated the contour.
                    if !matches!(geometry, Geometry::Fill { .. }) {
                        item.source.segment_widths = widths;
                    }
                    drawing.entities.push(Item {
                        source: item.source.clone(),
                        style: item.style.clone(),
                        geometry,
                    });
                }
            }
        }
    }
    Ok(())
}
