**Their words:** no new message of theirs since the last entry; the measurement finished.

**What I did:**

- The corpus ran: 21 messages, layer 1 alone and layers 1+2, on Haiku and Sonnet, one session each. Saved, as the files show: Haiku 16/21 and 19/21, Sonnet 19/21 and 18/21.
- I read the misses. In each, Claude had tried the right save, but the command needed an approval nobody can give in `claude -p`. 14 of the 17 such saves had a semicolon in a sentence.
- So I also scored noticing apart from approval, from the commands Claude tried: 21/21 in all four setups.
- I didn't loosen the shell-character check: they had decided to keep it strict.

**Files changed:** `e2e/corpus.py`

**Where it stands:** measurement done, one run per message. Waiting for their call on semicolons inside quotes. The README and the video are still to make.
