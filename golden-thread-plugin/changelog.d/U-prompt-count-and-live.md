- The automatic-cut policy now counts every prompt since the last compaction, not only those in the last 512 KB of
  the transcript. It keeps a small position file per session and reads only what is new.
- GT Live no longer goes blank when one session record is damaged.
