# Sift intent

This is the standing purpose of Sift. Read it before changing behavior, goals, or the Rattle project brief. Later work should move Sift toward this, not away from it.

## What Sift is for

Sift is a file-agnostic index keyed on content and meaning, not on file names or paths.

It should be able to say where any file is, across drives and folders, by what the file contains. The index stores the content identity (SHA-256) and what is known about that content. A path is only one occurrence of that content. The same bytes in two places are one asset with two locations. A rename or a move does not change what the file is.

The file itself may later be missing, on a disconnected drive, or lost. The index should still know that the file existed, what it contained, and where it was last seen. Keeping copies findable is part of the aim, not a reason to treat the path as the identity.

Ordinary file systems are built to find files by name and folder. Sift is built so a person, and an AI, can find a file by its content and meaning, wherever it lives.

## How content becomes searchable

Each way of reading a file is a plugin. A plugin looks at a file, runs a process, and outputs metadata. Sift indexes that metadata and scores it later. Each plugin can be upgraded on its own. Every indexed record stores which plugin version produced it, so an upgrade re-runs only the affected files.

Plugins that belong to this intent include:

- file metadata
- native text
- OCR
- visual embeddings
- audio transcription, optional, and kept only if real footage search shows it helps find the right second
- voiceprints, a future index key: find clips where a particular person is speaking, without caring which drive or folder the clip is on

Do not add object detection or AI summaries unless real use shows they help someone find a file. Do not download bundled local audio, vision, or language models as the plan.

## How to tell work is on course

A change is on course when it makes content findable by meaning, keeps SHA-256 as the identity, treats paths as occurrences, and records which plugin version produced each indexed result.

A change is drift when it makes the path or file name the identity, optimizes benchmark scores or speed instead of finding the right file, page, or second of footage, or adds capabilities that do not help find a file.

Each goal loop should try Sift the way a person would, on real or messy files, and adjust the next goal from that use.
