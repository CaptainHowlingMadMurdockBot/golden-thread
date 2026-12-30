- **Added: the console server walks a guide.** `/api/guide/start|next|back|cancel`: gt holds the walk, checks each
  form's answers, and prepares a change step itself. Which guide and step prepared it is bound into the hash you
  approve, and the walk moves on only from gt's own record of the apply. No page screen uses these routes yet, and a
  terminal step shows its command to copy instead of running it.
