// The whitepaper of Nomon. Build it with `mise exec -- uv run --locked python paper/build.py`.
#import "style.typ": *
#show: paper

#align(center)[
  #text(size: 19pt, weight: "bold")[Nomon: a contest for exact software updates]
  #v(2pt)
  Whitepaper, version #n("version"), draft \
  Rules version #n("rules.version"), testnet subnet #n("netuid"), chain read on #n("read.date") \
  #link("https://github.com/beautifulrem/nomon")
]
#v(6pt)

#include "text/abstract.typ"
#outline(depth: 1, title: [Contents])
#include "text/introduction.typ"
#include "text/model.typ"
#include "text/contest.typ"
#include "text/record.typ"
#include "text/rewards.typ"
#include "text/validation.typ"
#include "text/security.typ"
#include "text/evaluation.typ"
#include "text/limits.typ"
#bibliography(read("references.json", encoding: none), title: [References], style: "ieee")
#include "text/appendix.typ"
