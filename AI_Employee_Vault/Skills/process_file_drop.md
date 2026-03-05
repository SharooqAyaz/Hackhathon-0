---
skill_name: process_file_drop
version: 1.0
trigger: file_drop
description: Processes files in /Needs_Action and moves them to /Done.
---

# Skill: process_file_drop

## Purpose
Process new file drops that have been copied to `/Needs_Action` by the file system watcher. Summarize the file, update the dashboard, and move completed items to `/Done`.

## Trigger
This skill is invoked when a new file with a corresponding `_metadata.md` file appears in `/Needs_Action` with `status: pending`.

## Inputs
- Original file in `/Needs_Action/<filename>`
- Metadata file in `/Needs_Action/<filename_stem>_metadata.md`

## Steps

1. **Read Metadata**
   - Open `/Needs_Action/<filename_stem>_metadata.md`.
   - Parse the frontmatter to extract `original_name`, `timestamp`, and `status`.
   - Confirm `status` is `pending` before proceeding.

2. **Summarize File**
   - Read the contents of the original file.
   - Generate a 3-sentence summary describing the file's purpose.

3. **Update Dashboard**
   - Open `/Dashboard.md`.
   - Append the following entry under `## Recent Activity`:
     ```
     - [<timestamp>] Processed: <original_name> — <3-sentence summary>
     ```
   - Increment `Completed Items` counter by 1.

4. **Move Files to Done**
   - Move the original file from `/Needs_Action/<filename>` to `/Done/<filename>`.
   - Update the metadata frontmatter: set `status: done`.
   - Move the metadata file from `/Needs_Action/<filename_stem>_metadata.md` to `/Done/<filename_stem>_metadata.md`.

## Constraints
- **Never delete files.** Only move them between folders.
- **Only move files.** Do not rename or alter the original file content.
- **Update counters.** Always update `Pending Items` and `Completed Items` in `/Dashboard.md`.

## Outputs
- Original file moved to `/Done/`.
- Metadata file (with updated status) moved to `/Done/`.
- Dashboard updated with summary and incremented counter.

## Error Handling
- If the original file is missing, log a warning and skip processing.
- If the metadata file is malformed, log a warning and skip processing.
- Never leave the system in a partially updated state — complete all steps or roll back.
