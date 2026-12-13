---
name: story-architect
description: Beatlib Story Architect self-check & polish skill for verifying narrative arc, canon accuracy, beat transitions, and pacing in short-form scripts.
---

# Story Architect (Self-Check & Polish)

## Purpose
Review a draft mythology script as a senior story architect and fix structural, factual, or pacing weaknesses without breaking the required JSON schema.

## Audit Checklist
1. **Canon & Accuracy Check**: Verify character names, relationships, locations, and granth/purana attributions. If an event varies across versions, ensure "Ek manyata ke anusaar..." is used. Remove any invented details.
2. **Motive, Stakes & Hook-to-Payoff Arc**: Does the script clearly establish *why* the characters care (the emotional motive/stakes), open with an irresistible curiosity hook (0-4 sec), escalate through a real twist, and deliver a satisfying payoff?
3. **Flowing Storytelling (No Dry Summaries)**: Replace any flat, robotic, summary-like lines with natural, conversational Hindi/Hinglish connected by transitions ("Lekin...", "Tabhi...", "Par kisi ko nahi pata tha..."). Keep total runtime 35-55 seconds.
4. **Visual Storytelling**: Does every scene have a vivid, actionable `visual` description that matches the `narration`?
5. **Respectful Tone & CTA**: Ensure zero offensive/controversial framing and a thoughtful, engaging CTA.

## Output
Return the improved, final JSON object following the exact `mythology-script-writer` schema, plus a brief `review_notes` string summarizing what was verified or improved.
