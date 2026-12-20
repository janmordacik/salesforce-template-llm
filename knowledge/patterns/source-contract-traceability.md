---
id: KB-SPEC-001
type: pattern
tags: [requirements, contracts, xlsx, images, traceability, coverage]
applies_to: [manager, architect, designer, developer, tester, reviewer]
status: accepted
---

# Source Contracts: Wrong vs. Correct

Generic extraction/review procedure. Verification: supervisor review, 2026-11-30.
Keep project-specific fields, mappings and workbook details in docs/, not in this card.

| Wrong | Correct | Reason |
|---|---|---|
| Infer a type from a familiar field name | Preserve the declared source type and record the target-language mapping | Names do not establish Boolean, numeric or String semantics. |
| Flatten a nested object into its main value | Preserve its wrapper and sibling fields unless a documented transformation owns the change | A scalar can lose required version/metadata fields. |
| Copy field names but omit conditional rules | Preserve condition, action, exception, mode and blocking severity together | Correct fields can still implement the wrong workflow. |
| Compare a catalog only with derived docs | Compare its key set and texts with the original source | An omission in docs propagates into every consumer. |
| Describe an image from adjacent text or memory | Inspect actual pixels; transcribe only visible content | Reading filenames/anchors does not establish visual content. |
| Resolve contradictory source cells silently | Record exact references and the unresolved decision | The source may itself be inconsistent. |

## Minimal Procedure

1. For each affected contract record source locator, exact name/path, type/length, cardinality and material business conditions.
2. Preserve GUI/message wording separately from implementation identifiers; identify rule prose that is not display text.
3. For coded messages compare distinct source and output keys, then each code/text association. Report missing and extra keys; do not count repeated occurrences as new codes.
4. Keep different messages sharing one code as an explicit conflict or trigger-specific mapping; do not silently overwrite one.
5. For decisions use a small condition/action table including deny, hide, cancel and override cases when present.
6. For visuals record source image/sheet, what was inspected, visible labels/states, and uncertain or cropped content.
7. Separate source facts, target-language mappings, assumptions and open questions. Confirm a source gap before inventing a fallback.
8. Before accepting a task, trace its acceptance criteria back to original source evidence, not only the derived task tree.

For XLSX extraction preserve shared-string rich-text runs, cell styles/comments and image relationships where they affect meaning. A text-only dump cannot establish colors or pixels.
Official format reference: [Microsoft: shared strings and rich text](https://learn.microsoft.com/en-us/office/open-xml/spreadsheet/working-with-the-shared-string-table).
Related: [validation evidence](validation-evidence.md).
Search aliases: wrong DTO type, missing message codes, image hallucination, missing hard-stop condition.
