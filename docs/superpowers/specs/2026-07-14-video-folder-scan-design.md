# Video Folder Scan Design

## Goal

Include supported video files in Folder Scanner and recognize identities from exactly eleven temporary frames at 2%, 10%, 20%, …, 90%, and 98% of each video.

## Behavior

- Folder traversal recognizes `.mp4`, `.avi`, `.mov`, `.mkv`, and `.flv` alongside images.
- `FaceEngine.analyze_video` seeks precisely the eleven agreed frame positions and never writes an extracted frame to disk.
- A successfully recognized video produces one `Photo` record for the video and one representative `Face` using the best detected face/embedding. It enters the existing assignment and clustering workflow.
- A readable video without a detected face stays an active media record without a `Face`; unreadable video is marked corrupt. Neither case stops the batch.
- File hashes continue to deduplicate videos and rebind a missing stored path when a matching video is scanned again.

## Constraints

- Video frames are transient memory buffers only; no PNG/JPEG frame is created, staged, previewed, or copied to a person folder.
- The scan cancellation event is checked before each video begins; one ongoing video inference completes cooperatively.
- Existing image ingestion behavior remains unchanged.

## Verification

- Unit tests prove traversal includes video extensions.
- Ingestion tests use a fake video analysis result to prove one video creates one Photo, Face, and Embedding without relying on a real codec/model.
- Existing frame-position tests verify the FaceEngine ratios remain exactly eleven agreed positions.
