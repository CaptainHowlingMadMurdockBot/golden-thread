- **Changed: opening a workflow from the console opens a tab in the console's own tab strip, not a window.** The Workflows
  page's "View flow" and the flow viewer's "Edit" and "Edit this section" now ask the console for a tab: "workflows:NAME"
  (the editor, titled with the workflow's name) or "flow:NAME" (the picture, "Flow: NAME"). A tab already open is
  activated, never duplicated; tabs close like any other, come back on a reload, and a workflow that has since gone shows
  the page's own "There is no workflow of yours called NAME" notice. Outside the console (a window of its own, or the
  page opened directly) the same window goes there instead of opening a popup. The explicit "Pop out" button in the
  editor, "Open in its own window" on the viewer, and a tab's right-click "Pop out" still open a window. Limit: a
  second "Edit this section" on a workflow whose editor tab is already open only activates that tab.
