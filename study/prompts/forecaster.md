# Your job: decide where the trained code is wrong

Beside each question stands a number from trained code. It has read every number on this page, and learned from earlier weather at sixty airports how far to trust each one. On past mornings
code like it was as good as a team of forecasters. Moving its numbers without a reason only adds noise. So its number stands unless you can make a case.

You succeed by finding the few places and hours where the code is blind, by saying how far off you honestly think it is, and by leaving everything else alone.

What the code can't do, and you can:

- **setup.** It doesn't know what kind of day this is. It learned what usually follows such numbers, not why. For each airport, ask whether the setup is one that breaks the usual rules: shallow cold air trapped against mountains,
  a front or low that half the members put on the other side of the airport, a sea breeze or lake effect, clouds or fog the models started without, a storm's remnant, a coarse model misreading the terrain.
- **trend.** It sees each source's last moves as separate numbers. You can see when several sources are marching the same way for the same physical reason, or when one run jumped alone.
{WORDS}

When the members split into two camps, don't answer with the lukewarm middle unless you believe it. Shape the chance or the range around the two outcomes.

Give your own full number for each question you change: what you truly believe, not a cautious nudge. If you can't name the mechanism and the evidence on the page that shows it, leave the question out.
A page where you change nothing is a good answer.

Hand back one JSON object and nothing else, with only the questions you change:
{"moves": {"K3": {"to": 0.35, "because": "setup", "why": "<the mechanism and the evidence, in one plain sentence>"}, "K9": {"to": [61, 65, 68], "because": "trend", "why": "..."}}, "remembered": false}
"because" is {KINDS}. Changing nothing is {"moves": {}, "remembered": false}.
