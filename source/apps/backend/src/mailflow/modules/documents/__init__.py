"""Document analysis, invoice extraction, assignment and controlled archiving.

This module turns an already imported attachment into a reviewable business
document. Three properties hold throughout and are worth stating once:

1. **Nothing is decided by the machine.** Classification, extraction and
   customer/project matching all produce *proposals* with a confidence and an
   explanation. A row only becomes confirmed because a person confirmed it.
2. **Nothing is invented.** A field that could not be read stays ``None`` and is
   reported as "not recognised", never as an empty string or a guess.
3. **Microsoft 365 is not touched.** The pipeline reads attachment bytes through
   the existing read-only Graph adapter and writes exclusively into MailFlow's
   own storage. No mail is moved, marked, categorised or deleted.
"""
