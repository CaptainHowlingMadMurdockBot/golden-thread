- **Added: image hover preview in the gt console.** Hovering a pasted image's thumbnail in the prompt chips (or tabbing
  to its remove button) shows the same image larger, above the chip, after a quarter second; moving away, Escape,
  scrolling or removing the image hides it. The larger picture is the thumbnail's own `/asset/<id>` address on the
  console server, so no new address is contacted, the page's `img-src 'self'` policy is unchanged and nothing is
  fetched until the preview opens. A source that is not a plain `/asset/` path is ignored. The preview for a file
  named in the transcript is unchanged. Not in this release: previews for images named in transcript lines and server
  side resolving of image references. [tests: test_gt_ui_image_hover]
