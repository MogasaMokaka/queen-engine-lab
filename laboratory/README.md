# The laboratory

New ideas for the engine, built and tested apart from everything that is live. Branch `laboratory`, own engine
build, own notes (`cloud/laboratory/`), own match names (`L_...`). Nothing from here goes to the bot by itself:
an idea that wins all its matches waits for the owner.

**Where the ideas come from:** all three were seen in MoruMori (https://github.com/VSHT3/MoruMori-1, Rust, GPL-3.0). Only the
ideas: no line of its code was copied or translated, and none of its networks, numbers or games are used. Our code,
our networks and our training data (public games of Leela Chess Zero) are our own work.

- **A, different networks on threads:** every second search thread uses a second network of ours. Option
  `Second Network File`. With one thread, or without the file, nothing changes.
- **B, endgame network:** a second network takes over when few pieces are left. Options `Endgame Network File` and
  `Endgame Pieces` (0: never).
- **C, threats as inputs:** only a plan, `laboratory/THREATS.md`.

**Rules** (`ideas.py`): always against the newest approved version, with the same settings on both sides and no endgame tables, because
the phone has none. A match that is not won ends the attempt; after three attempts the idea is closed. Won means: the fast matches,
the long match by more than the margin, and not worse at phone speed.

**Machines:** one of GitHub's twenty, which count for all our repos together: 18 play the normal test queue, and one
must stay free for the training loop. None during the nightly learning (22:00 to 04:00 UTC).

`python -m laboratory.matches plan | play PART | combine FOLDER | report`, run by `.github/workflows/laboratory.yml`.
