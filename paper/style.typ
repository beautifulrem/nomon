// Layout, figures and the way to a number. The words of the paper are in text/, and no digit is typed there.
#let data = json("numbers.json")

#let n(key) = data.values.at(key)

#let ink = luma(30)
#let soft = luma(235)

#let paper(body) = {
  set document(title: "Nomon: a contest for exact software updates", author: "Nomon maintainers")
  set page(paper: "a4", margin: (x: 24mm, y: 24mm), numbering: "1")
  set text(font: "Libertinus Serif", size: 10pt, lang: "en", hyphenate: false)
  set par(justify: true, leading: 0.62em, spacing: 0.9em)
  set heading(numbering: "1.1")
  set list(indent: 6pt)
  set enum(indent: 6pt)
  show heading.where(level: 1): set text(size: 14pt)
  show heading.where(level: 1): set block(above: 1.6em, below: 0.8em)
  show heading.where(level: 2): set text(size: 11pt)
  show heading.where(level: 2): set block(above: 1.3em, below: 0.6em)
  show raw: set text(font: "DejaVu Sans Mono", size: 0.82em)
  show raw.where(block: true): block.with(fill: soft, inset: 8pt, width: 100%, breakable: false)
  show figure.where(kind: table): set block(breakable: true)
  show figure.caption: set text(size: 9pt)
  show figure.where(kind: table): set figure.caption(position: top)
  show figure.where(kind: table): it => {
    show figure.caption: set block(sticky: true)
    it
  }
  show link: set text(fill: rgb("#1f3d7a"))
  body
}

// A table with a rule under its head. `columns` is what Typst takes, `rows` is an array of arrays of text or content.
#let grid-table(caption, columns, head, rows, size: 8.5pt, numbers: ()) = figure(
  caption: caption,
  kind: table,
  {
    set text(size: size, hyphenate: true)
    set par(justify: false, leading: 0.5em)
    table(
      columns: columns,
      align: (x, y) => if x in numbers { right } else { left },
      stroke: none,
      inset: (x: 4pt, y: 3pt),
      table.hline(stroke: 0.8pt),
      table.header(..head.map(strong)),
      table.hline(stroke: 0.4pt),
      ..rows.flatten(),
      table.hline(stroke: 0.8pt),
    )
  },
)

#let statement(kind, name, body) = block(
  width: 100%,
  inset: (left: 8pt, y: 4pt),
  stroke: (left: 1.5pt + ink),
  [*#kind* (#name)*.* #body],
)

#let algorithm(caption, body) = figure(
  caption: caption,
  kind: "algorithm",
  supplement: "Algorithm",
  block(width: 100%, stroke: (y: 0.8pt), inset: (y: 6pt), align(left, { set text(size: 9pt); body })),
)

// Lines through points in percent. Each line has its own dash and its own mark, so that it reads in grey.
#let power-plot(series, names) = {
  let (w, tall) = (300pt, 150pt)
  let (most-x, most-y) = (10, 100)
  let at(p) = (p.at(0) / most-x * w, tall - p.at(1) / most-y * tall)
  let dashes = ("solid", "dashed", "dotted")
  let marks = (circle(radius: 2.4pt, fill: ink), square(size: 4.6pt, fill: white, stroke: ink), circle(radius: 2.4pt, fill: white, stroke: ink))
  box(width: w + 90pt, height: tall + 34pt, {
    set text(size: 8pt)
    for y in (0, 25, 50, 75, 100) {
      place(dx: 28pt, dy: tall - y / most-y * tall, line(length: w, stroke: 0.3pt + luma(190)))
      place(dx: 0pt, dy: tall - y / most-y * tall - 4pt, box(width: 24pt, align(right)[#y%]))
    }
    for x in (0, 2, 4, 6, 8, 10) {
      place(dx: 28pt + x / most-x * w - 8pt, dy: tall + 5pt, box(width: 16pt, align(center)[#x%]))
    }
    place(dx: 28pt, dy: tall + 18pt, box(width: w, align(center)[true gain over the holder, on every task]))
    for (i, name) in names.keys().enumerate() {
      let points = series.at(name)
      place(dx: 28pt, curve(
        stroke: (paint: ink, thickness: 1pt, dash: dashes.at(i)),
        curve.move(at(points.first())),
        ..points.slice(1).map(p => curve.line(at(p))),
      ))
      for p in points {
        let (x, y) = at(p)
        place(dx: 28pt + x - 2.4pt, dy: y - 2.4pt, marks.at(i))
      }
      place(dx: w - 70pt, dy: tall - 50pt + i * 13pt, box(fill: white, inset: 1pt, {
        box(baseline: -2pt, line(length: 20pt, stroke: (paint: ink, dash: dashes.at(i))))
        h(3pt)
        box(marks.at(i))
        h(3pt)
        names.at(name)
      }))
    }
  })
}

#let burned-bars(rows) = {
  set text(size: 8pt)
  set align(left)
  grid(
    columns: (90pt, 240pt, 40pt),
    row-gutter: 5pt,
    column-gutter: 6pt,
    align: (right + horizon, left + horizon, left + horizon),
    ..rows
      .map(((gain, burned)) => (
        [#gain a year],
        box(width: 240pt, height: 11pt, stroke: 0.5pt + ink, {
          place(rect(width: burned / 100 * 240pt, height: 11pt, fill: luma(170)))
        }),
        [#calc.round(burned)%],
      ))
      .flatten(),
  )
}

#let timeline(events) = {
  set text(size: 8pt)
  set par(justify: false)
  grid(
    columns: (1fr,) * events.len(),
    ..events.map(((at, what)) => {
      stack(dir: ttb, spacing: 4pt, strong(at), line(length: 100%, stroke: 1.2pt), box(circle(radius: 2.5pt, fill: ink)), box(inset: (right: 5pt), what))
    }),
  )
}

#let boxes(items, height: 62pt, gap: 16pt) = {
  set text(size: 8.5pt)
  set par(justify: false)
  let cells = items.map(((name, what)) => rect(width: 100%, height: height, inset: 5pt, stroke: 0.8pt, align(left)[*#name* \ #what]))
  grid(
    columns: (1fr, gap) * (items.len() - 1) + (1fr,),
    align: horizon + center,
    ..cells.intersperse(sym.arrow.r)
  )
}
