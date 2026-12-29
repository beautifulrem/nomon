#import "../style.typ": *

#block(inset: (x: 14mm))[
  *Abstract.* A software update repeats most of what the user already has. Nomon is a Bittensor subnet on testnet with rules to pay for programs which send less of it. Nobody has been paid yet. A miner commits a packer and an unpacker first. The programs are then tested on updates that were published later, and every restored file must have the right SHA-256. A new program becomes the record holder only through a betting test. With at most #n("p.max_entries") entries in a season, the test gives a program without a real gain a record in at most #n("p.season_error_ppm") of seasons in each domain, if noise shared by a whole round stays small. A gain here is a mean over tasks with a cap on each task, and not a saving of total bytes. Our own simulation breaks this bound when a round shares #n("stress") of the noise. Only proven gains are paid, the pay halves every #n("p.season_rounds") rounds, and what nobody earned is burned. Stakers can move a bounded part of the pay between kinds of updates. On #n("start.pairs") recorded pairs of native software, all for arm64, our start line needed #n("start.patch") less than the best general tool of each pair, in the geometric mean, or #n("start.cost") less with its unpacker counted. We improved it after we had seen these pairs, so a test on fresh updates is still missing. *On the public testnet only a trial with one task has run, and no daily round yet: at the reading of #n("read.date") it held #n("read.rounds") daily rounds and #n("read.records") records.* We prove the rule, simulate attacks on it, and list with dates what is still unproven.
]

#figure(
  boxes(
    (
      ([Commit], [A miner fixes its program by a hash on the chain]),
      ([Later updates], [Files published after that are drawn as tasks]),
      ([Exact test], [Every file comes back bit for bit, and its bytes are counted]),
      ([Record], [A betting test decides whether the gain is real]),
      ([Pay], [Proven gain is paid and fades; the rest is burned]),
    ),
    height: 78pt,
    gap: 12pt,
  ),
  caption: [One entry, from the commitment to the pay.],
) <fig-entry>
