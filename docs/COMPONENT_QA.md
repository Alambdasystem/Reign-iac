# REIGN component and conversation checks

Use Node 22 and Python 3.13 with the dependencies in the application validation workflow. Run from the repository root.

| Command | Coverage |
| --- | --- |
| `python scripts/check_components.py` | Web modules and backend unittest discovery |
| `python scripts/check_components.py --speech` | Voice, speech, live chat, portrait and avatar tests |
| `python scripts/check_components.py --web-only` | Web checks without backend packages. Combine with --speech for quick iteration. |

Read skipped counts in the logs. PR validation separately runs PostgreSQL integration and container smoke including scripts/speech_ui_smoke.py. The synthetic gap is the second scheduled start minus the first scheduled end. Require absolute gap below 1 ms for the prepared pair. This excludes silence inside the audio, late network delivery and live microphone turns.

## Feature walkthrough

Use two disposable pilot accounts, separate browser profiles and synthetic data. Record build, device, browser, audio route, observed result and reproduction steps. Mark untested paths explicitly. Keep private links, credentials, audio and user data out of logs.

| Area | Exercise | Expected |
| --- | --- | --- |
| Access | Register, sign out, mistype password, sign back in | Immediate pilot entry, rejected wrong password, no operator privileges |
| Chat | Create two chats, reload, reopen the first | Correct messages and ordering, no cross-room history |
| Groups | Invite second account, redeem, retry in another profile, both ask REIGN | Single redemption, shared replies, correct speakers |
| Voice | Follow the protocol below, mute and leave mid-reply | No continuation after leave, capture ends |
| Avatar | Inspect front and both profiles at rest and while speaking, disable avatar | No detached teeth or lip penetration, face rests on silence, audio continues without rendering |
| Calls | Join and rejoin, deny camera, toggle mic, share and stop a test screen | Accurate participant and track states, graceful denial, no lingering capture |
| Browser and remote nodes | Check restricted pilot view, then use authorized test workspace for takeover, release and disconnect | Only entitled controls available, stale input rejected |
| Tools and data | Use fixtures for mail, files, connections and agent approvals, deny an action | No unauthorized side effect or leaked data |
| Recovery | Disconnect during reply, reconnect and refresh history | No replay of stale audio or duplicate messages |

## Conversation protocol

Repeat each case five times on desktop speakers, phone and Bluetooth. Compare with the previous build on the same network. Report premature replies, clipped words, interruptions that failed to stop playback, and median time from last word to first audible reply per route. Flag any cutoff and report latency changes before promotion.

1. Say “Put apples” then pause about half a second and finish “and pears on a pretend list.” Expect one complete turn. Repeat with a longer deliberate end pause. The 700 ms silence setting can add 250 ms to turn detection.
2. Ask for four short sentences. Listen for missing beginnings, repeated words, silence and expression resets. Compare a typed request with live speech. Check the first and final syllables against mouth motion.
3. Interrupt with “Wait, make it two.” Expect immediate interruption and one new response. Repeat with background noise and with another participant typing.
4. Switch tabs, suspend and resume audio, then leave while speaking. Check that the next room stays quiet. Repeat on a slow connection and record buffering separately from generated pauses.
