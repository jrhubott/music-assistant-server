# Audible

## Authors and narrators

Authors and narrators are library artists. Audible has no id for narrators and gives one only for
some authors, so an artist is identified by role and name. The books of an artist come from the
library.

Audible lists translators as authors and names their role after the name. They are left out, unless
a book names nobody else.

The id of an author, where Audible gives one, is stored in the details of the provider mapping. The
library sync does not update those details, so each sync also saves the ids of all authors in the
cache, for an author whose id shows up later. The id is needed for the picture and biography, which
are requested when the metadata of the author is refreshed, not during the library sync.

## Listening progress

Progress moves both ways between the Audible app and Music Assistant.

- **From Audible:** the library sync marks finished books as played and sets the position of started
  ones. Audible's own time goes along, so the music controller keeps whichever progress is newer.
  Starting a book asks Audible for its position once more, so playback does not wait for a sync.
  Podcast episodes are not part of the library, so their progress comes with the list of episodes.
- **To Audible:** playback reports its position. Marking a book as unplayed sends position 0.

Only books that were started, finished or already have progress in Music Assistant are looked up, in
batches. A podcast can have hundreds of finished episodes, so its list looks up a finished one only
once. A second listen of it is noticed when the episode is played.

The rules below hold for podcast episodes too.

Music Assistant cannot clear the finished state of a book on Audible. It therefore remembers when a
book was marked as unplayed, and ignores what Audible recorded before that.

Audible may keep the finished state during a second listen, and a book can be marked as finished in
the app at any position. Music Assistant therefore remembers when a finished book was last heard.
Only a later position well before the end counts as a second listen.

## Bookmarks

Bookmarks set in the Audible app are listed next to those added in Music Assistant. They are read
only. Bookmarks added in Music Assistant stay there, because Audible's way to write them is
undocumented.

Only audiobooks have Audible bookmarks. A clip or note without a bookmark at its position is not
listed.

Audible bookmarks have no name. The title of a clip or the text of a note at the same position names
them, otherwise they are called by their position.

The address the bookmarks come from is unofficial and documented for the US marketplace only. When
it fails, the log has a warning and only the bookmarks stored in Music Assistant are listed.
