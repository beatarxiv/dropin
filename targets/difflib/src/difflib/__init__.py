"""Compare sequences and describe how they differ.

This is a drop-in replacement for the ``difflib`` module of CPython 3.13.15.  It has the
same names, arguments, results and exceptions.

For sequences of any hashable elements:

SequenceMatcher
    Finds the blocks that two sequences share, the edits that turn one into the other,
    and a similarity ratio.
Match
    One shared block.
get_close_matches
    Picks the sequences most similar to a given one, for example as spelling suggestions.

For text, given as lists of lines:

Differ, ndiff
    Produce a readable delta that also points at the changes inside a line.
restore
    Recovers either text from such a delta.
unified_diff, context_diff
    Produce the two formats that patch tools read.
diff_bytes
    Applies either of those to lines of bytes in an unknown encoding.
HtmlDiff
    Lays two texts out side by side in an HTML table.
IS_LINE_JUNK, IS_CHARACTER_JUNK
    Ready-made junk filters.

Everything is defined in this one file, as it is in CPython.  That way a pickled `Match`
names a class that the standard library has too, and code that replaces
``difflib.SequenceMatcher`` still changes what the other functions here use.
"""

# Derived from Lib/difflib.py of CPython 3.13.15, with changes.  See NOTICE and LICENSE.
# Copyright (c) 2001-2024 Python Software Foundation; All Rights Reserved

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from heapq import nlargest
from itertools import zip_longest
from types import GenericAlias
from typing import Any, Generic, Literal, NamedTuple, TypeVar, overload

__all__ = [
    "get_close_matches",
    "ndiff",
    "restore",
    "SequenceMatcher",
    "Differ",
    "IS_CHARACTER_JUNK",
    "IS_LINE_JUNK",
    "context_diff",
    "unified_diff",
    "diff_bytes",
    "HtmlDiff",
    "Match",
]

_T = TypeVar("_T")
_SequenceT = TypeVar("_SequenceT", bound=Sequence[Any])

# Tells whether a line or a character is junk.  Any true value counts as yes.
_JunkFilter = Callable[[str], object]

# One edit, (tag, i1, i2, j1, j2): what to do with a[i1:i2] to get b[j1:j2].
_Tag = Literal["replace", "delete", "insert", "equal"]
_Opcode = tuple[_Tag, int, int, int, int]


########################################################################
# Matching sequences
########################################################################


class Match(NamedTuple):
    """A block of elements that two sequences share.

    The block starts at index `a` of the first sequence and at index `b` of the second,
    and is `size` elements long.
    """

    a: int
    b: int
    size: int


def _calculate_ratio(matches: int, length: int) -> float:
    """Return the similarity of two sequences with `length` elements between them."""
    if length:
        return 2.0 * matches / length
    return 1.0


class SequenceMatcher(Generic[_T]):
    """Compares two sequences, a and b, of any type whose elements are hashable.

    The matcher finds the longest block that both sequences contain, then does the same
    with what lies to the left and to the right of it.  This does not always give the
    shortest list of edits, but the result tends to look right to people.

    >>> matcher = SequenceMatcher(None, "private Thread", "private volatile Thread")
    >>> for tag, i1, i2, j1, j2 in matcher.get_opcodes():
    ...     print(f"{tag:6} a[{i1}:{i2}] b[{j1}:{j2}]")
    equal  a[0:8] b[0:8]
    insert a[8:8] b[8:17]
    equal  a[8:14] b[17:23]
    >>> round(matcher.ratio(), 2)
    0.76

    A ratio over 0.6 usually means that the sequences are close matches.

    Two kinds of elements never start a match, although a match can grow to include them:

    * Junk elements are those in b for which ``isjunk(element)`` is true.  Blanks are a
      common choice when comparing lines of text character by character.
    * Popular elements are those whose repeats make up more than 1% of b, provided that b
      has at least 200 elements.  Skipping them makes long, repetitive inputs much faster
      to compare.  Pass ``autojunk=False`` to treat them like any other element.

    The matcher indexes b and caches its results.  To compare many sequences with a single
    one, pass that one to `set_seq2` once, and then each of the others to `set_seq1`.
    """

    isjunk: Callable[[_T], object] | None
    autojunk: bool
    a: Sequence[_T]
    b: Sequence[_T]

    #: The positions of each element in b, ascending, without junk and popular elements.
    b2j: dict[_T, list[int]]
    #: The elements of b that `isjunk` picked out.
    bjunk: set[_T]
    #: The elements of b that are too popular to start a match.
    bpopular: set[_T]

    # Results that are worked out on first use.
    fullbcount: dict[_T, int] | None  # how often each element occurs in b
    matching_blocks: list[Match] | None
    opcodes: list[_Opcode] | None

    @overload
    def __init__(
        self: SequenceMatcher[str],
        isjunk: Callable[[str], object] | None = None,
        a: Sequence[str] = "",
        b: Sequence[str] = "",
        autojunk: bool = True,
    ) -> None: ...

    @overload
    def __init__(
        self,
        isjunk: Callable[[_T], object] | None,
        a: Sequence[_T],
        b: Sequence[_T],
        autojunk: bool = True,
    ) -> None: ...

    @overload
    def __init__(
        self,
        isjunk: Callable[[_T], object] | None = None,
        *,
        a: Sequence[_T],
        b: Sequence[_T],
        autojunk: bool = True,
    ) -> None: ...

    def __init__(
        self,
        isjunk: Callable[[Any], object] | None = None,
        a: Sequence[Any] = "",
        b: Sequence[Any] = "",
        autojunk: bool = True,
    ) -> None:
        self.isjunk = isjunk
        self.autojunk = autojunk
        # The setters skip a sequence that they already have.  Starting from None makes them
        # take the first one.
        self.a = self.b = None  # type: ignore[assignment]
        self.set_seqs(a, b)

    def set_seqs(self, a: Sequence[_T], b: Sequence[_T]) -> None:
        """Set both sequences to compare.

        >>> matcher = SequenceMatcher()
        >>> matcher.set_seqs("abcd", "bcde")
        >>> matcher.ratio()
        0.75
        """
        self.set_seq1(a)
        self.set_seq2(b)

    def set_seq1(self, a: Sequence[_T]) -> None:
        """Set the first sequence, and keep the second one along with its index."""
        if a is self.a:
            return
        self.a = a
        self.matching_blocks = self.opcodes = None

    def set_seq2(self, b: Sequence[_T]) -> None:
        """Set the second sequence, and keep the first one."""
        if b is self.b:
            return
        self.b = b
        self.matching_blocks = self.opcodes = None
        self.fullbcount = None
        self.__chain_b()

    def __chain_b(self) -> None:
        """Index b: fill in `b2j`, `bjunk` and `bpopular`."""
        b = self.b
        b2j: dict[_T, list[int]] = {}
        self.b2j = b2j
        for j, element in enumerate(b):
            b2j.setdefault(element, []).append(j)

        # Calling isjunk is slow, so do it once per distinct element and not once per
        # position.
        self.bjunk = set()
        isjunk = self.isjunk
        if isjunk:
            self.bjunk.update([element for element in b2j if isjunk(element)])
            for element in self.bjunk:
                del b2j[element]

        self.bpopular = set()
        length = len(b)
        if self.autojunk and length >= 200:
            limit = length // 100 + 1
            self.bpopular.update(
                [element for element, places in b2j.items() if len(places) > limit]
            )
            for element in self.bpopular:
                del b2j[element]

    def find_longest_match(
        self, alo: int = 0, ahi: int | None = None, blo: int = 0, bhi: int | None = None
    ) -> Match:
        """Return the longest block that ``a[alo:ahi]`` and ``b[blo:bhi]`` share.

        Both ranges cover the whole sequence by default.  Of several longest blocks, this
        returns the one that starts first in a, and of those the one that starts first in
        b.  If there is no match at all, the result is ``Match(alo, blo, 0)``.

        >>> SequenceMatcher(None, " abcd", "abcd abcd").find_longest_match()
        Match(a=0, b=4, size=5)

        The search first looks for the longest block without any junk or popular elements.
        It then extends that block in both directions as far as the sequences agree, first
        up to the nearest junk and then over junk only.  If blanks are junk, the blank
        above cannot start a match, and the first "abcd" in b wins:

        >>> matcher = SequenceMatcher(lambda x: x == " ", " abcd", "abcd abcd")
        >>> matcher.find_longest_match()
        Match(a=1, b=0, size=4)
        """
        # Stripping a common prefix or suffix first would be faster but wrong.  In "ab" and
        # "acab" it would match the two "a"s at the front and so miss the longer "ab".
        a, b, b2j, bjunk = self.a, self.b, self.b2j, self.bjunk
        if ahi is None:
            ahi = len(a)
        if bhi is None:
            bhi = len(b)
        best_i, best_j, best_size = alo, blo, 0

        # sizes[j] is the size of the match that ends with a[i - 1] and b[j].
        sizes: dict[int, int] = {}
        for i in range(alo, ahi):
            get_size = sizes.get
            next_sizes: dict[int, int] = {}
            for j in b2j.get(a[i], ()):
                if j < blo:
                    continue
                if j >= bhi:
                    break
                size = next_sizes[j] = get_size(j - 1, 0) + 1
                if size > best_size:
                    best_i, best_j, best_size = i - size + 1, j - size + 1, size
            sizes = next_sizes

        # b2j has no junk or popular elements, so they can still surround the match.
        for junk in (False, True):
            while (
                best_i > alo
                and best_j > blo
                and (b[best_j - 1] in bjunk) is junk
                and a[best_i - 1] == b[best_j - 1]
            ):
                best_i, best_j, best_size = best_i - 1, best_j - 1, best_size + 1
            while (
                best_i + best_size < ahi
                and best_j + best_size < bhi
                and (b[best_j + best_size] in bjunk) is junk
                and a[best_i + best_size] == b[best_j + best_size]
            ):
                best_size += 1

        return Match(best_i, best_j, best_size)

    def get_matching_blocks(self) -> list[Match]:
        """Return all matching blocks, in the order in which they appear.

        Blocks do not overlap, and two blocks that touch in both sequences are reported as
        one.  The last block is always ``Match(len(a), len(b), 0)``, and it is the only one
        of size 0.

        >>> SequenceMatcher(None, "abxcd", "abcd").get_matching_blocks()
        [Match(a=0, b=0, size=2), Match(a=3, b=2, size=2), Match(a=5, b=4, size=0)]
        """
        if self.matching_blocks is not None:
            return self.matching_blocks
        len_a, len_b = len(self.a), len(self.b)

        # Match one region, then the regions on either side of that match.  A list of the
        # regions to do takes the place of recursion, which could go too deep.
        found: list[Match] = []
        regions = [(0, len_a, 0, len_b)]
        while regions:
            alo, ahi, blo, bhi = regions.pop()
            match = self.find_longest_match(alo, ahi, blo, bhi)
            i, j, size = match
            if size:
                found.append(match)
                if alo < i and blo < j:
                    regions.append((alo, i, blo, j))
                if i + size < ahi and j + size < bhi:
                    regions.append((i + size, ahi, j + size, bhi))
        found.sort()

        blocks: list[Match] = []
        for i, j, size in found:
            if blocks:
                last_i, last_j, last_size = blocks[-1]
                if last_i + last_size == i and last_j + last_size == j:
                    blocks[-1] = Match(last_i, last_j, last_size + size)
                    continue
            blocks.append(Match(i, j, size))
        blocks.append(Match(len_a, len_b, 0))
        self.matching_blocks = blocks
        return blocks

    def get_opcodes(self) -> list[_Opcode]:
        """Return the edits that turn a into b, as ``(tag, i1, i2, j1, j2)`` tuples.

        The tag says what to do:

        ==========  =========================================
        "replace"   Replace ``a[i1:i2]`` by ``b[j1:j2]``.
        "delete"    Delete ``a[i1:i2]``.  Here ``j1 == j2``.
        "insert"    Insert ``b[j1:j2]`` at ``a[i1:i1]``.  Here ``i1 == i2``.
        "equal"     Do nothing, as ``a[i1:i2] == b[j1:j2]``.
        ==========  =========================================

        The first edit starts at 0 in both sequences, and each of the others starts where
        the one before it ends.

        >>> a, b = "qabxcd", "abycdf"
        >>> for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b).get_opcodes():
        ...     print(f"{tag:7} {a[i1:i2]!r:4} -> {b[j1:j2]!r}")
        delete  'q'  -> ''
        equal   'ab' -> 'ab'
        replace 'x'  -> 'y'
        equal   'cd' -> 'cd'
        insert  ''   -> 'f'
        """
        if self.opcodes is not None:
            return self.opcodes
        opcodes: list[_Opcode] = []
        self.opcodes = opcodes
        i = j = 0
        for block_i, block_j, size in self.get_matching_blocks():
            # The edits so far turn a[:i] into b[:j].  Add one for the gap before this
            # block, if there is a gap, and one for the block itself.
            if i < block_i and j < block_j:
                opcodes.append(("replace", i, block_i, j, block_j))
            elif i < block_i:
                opcodes.append(("delete", i, block_i, j, block_j))
            elif j < block_j:
                opcodes.append(("insert", i, block_i, j, block_j))
            i, j = block_i + size, block_j + size
            if size:
                opcodes.append(("equal", block_i, i, block_j, j))
        return opcodes

    def get_grouped_opcodes(self, n: int = 3) -> Iterator[list[_Opcode]]:
        """Yield the edits in groups, leaving out long stretches without changes.

        Each group is a list like the one from `get_opcodes`.  It has up to `n` unchanged
        elements before its first change and after its last one, and at most ``2 * n``
        between two changes.

        >>> a = [str(number) for number in range(1, 40)]
        >>> b = a[:10] + ["new"] + a[10:30] + a[31:]
        >>> for group in SequenceMatcher(None, a, b).get_grouped_opcodes(2):
        ...     print(group)
        [('equal', 8, 10, 8, 10), ('insert', 10, 10, 10, 11), ('equal', 10, 12, 11, 13)]
        [('equal', 28, 30, 29, 31), ('delete', 30, 31, 31, 31), ('equal', 31, 33, 31, 33)]
        """
        codes = self.get_opcodes()
        if not codes:
            codes = [("equal", 0, 1, 0, 1)]

        # Shorten the unchanged stretches at the start and at the end.  This changes the
        # list that get_opcodes() has cached, which CPython does too.
        tag, i1, i2, j1, j2 = codes[0]
        if tag == "equal":
            codes[0] = tag, max(i1, i2 - n), i2, max(j1, j2 - n), j2
        tag, i1, i2, j1, j2 = codes[-1]
        if tag == "equal":
            codes[-1] = tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n)

        group: list[_Opcode] = []
        for tag, i1, i2, j1, j2 in codes:
            if tag == "equal" and i2 - i1 > n + n:
                # End this group in the middle of a long unchanged stretch, and start the
                # next one with the other end of it.
                group.append((tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n)))
                yield group
                group = []
                i1, j1 = max(i1, i2 - n), max(j1, j2 - n)
            group.append((tag, i1, i2, j1, j2))
        if group and not (len(group) == 1 and group[0][0] == "equal"):
            yield group

    def ratio(self) -> float:
        """Return how similar the sequences are, from 0.0 to 1.0.

        This is ``2.0 * M / T``, where M is the number of elements that match and T is the
        number of elements in both sequences together.  Identical sequences give 1.0, and
        sequences with nothing in common give 0.0.

        This needs the matching blocks, which take time to find.  `quick_ratio` and
        `real_quick_ratio` are much faster and never lower, so try them first if you only
        need to know whether the ratio is high enough.

        >>> matcher = SequenceMatcher(None, "abcd", "bcde")
        >>> matcher.ratio(), matcher.quick_ratio(), matcher.real_quick_ratio()
        (0.75, 0.75, 1.0)
        """
        matches = sum(size for _, _, size in self.get_matching_blocks())
        return _calculate_ratio(matches, len(self.a) + len(self.b))

    def quick_ratio(self) -> float:
        """Return an upper bound on `ratio` that is fairly quick to compute.

        It counts the elements that the sequences have in common, whatever their order.
        """
        if self.fullbcount is None:
            fullbcount: dict[_T, int] = {}
            for element in self.b:
                fullbcount[element] = fullbcount.get(element, 0) + 1
            self.fullbcount = fullbcount
        fullbcount = self.fullbcount

        # How often each element of b is still available to match an element of a.
        available: dict[_T, int] = {}
        matches = 0
        for element in self.a:
            if element in available:
                count = available[element]
            else:
                count = fullbcount.get(element, 0)
            available[element] = count - 1
            if count > 0:
                matches += 1
        return _calculate_ratio(matches, len(self.a) + len(self.b))

    def real_quick_ratio(self) -> float:
        """Return an upper bound on `ratio` that is very quick to compute.

        It only looks at the lengths: no more elements can match than the shorter sequence
        has.
        """
        len_a, len_b = len(self.a), len(self.b)
        return _calculate_ratio(min(len_a, len_b), len_a + len_b)

    @classmethod
    def __class_getitem__(cls, item: object, /) -> GenericAlias:
        """Return the type that ``SequenceMatcher[str]`` stands for.

        Type checkers go by the base class instead.  Without this method, the result would
        be an object of a different type than in CPython.
        """
        return GenericAlias(cls, item)


def get_close_matches(
    word: _SequenceT,
    possibilities: Iterable[_SequenceT],
    n: int = 3,
    cutoff: float = 0.6,
) -> list[_SequenceT]:
    """Return the possibilities that are most similar to `word`, the best one first.

    `word` and the possibilities are usually strings, but any sequences that
    `SequenceMatcher` accepts will do.

    The result has at most `n` items, and `n` must be greater than 0.  Possibilities with a
    similarity ratio below `cutoff` are left out.  The cutoff is a number from 0.0 to 1.0.

    >>> get_close_matches("appel", ["ape", "apple", "peach", "puppy"])
    ['apple', 'ape']
    >>> get_close_matches("Apple", ["while", "except", "import"])
    []
    """
    if not n > 0:
        raise ValueError(f"n must be > 0: {n!r}")
    if not 0.0 <= cutoff <= 1.0:
        raise ValueError(f"cutoff must be in [0.0, 1.0]: {cutoff!r}")

    scored: list[tuple[float, _SequenceT]] = []
    matcher: SequenceMatcher[Any] = SequenceMatcher()
    matcher.set_seq2(word)
    for possibility in possibilities:
        matcher.set_seq1(possibility)
        # ratio() is slow, so let its quick upper bounds rule out most possibilities.
        if (
            matcher.real_quick_ratio() >= cutoff
            and matcher.quick_ratio() >= cutoff
            and matcher.ratio() >= cutoff
        ):
            scored.append((matcher.ratio(), possibility))
    return [possibility for _, possibility in nlargest(n, scored)]


########################################################################
# Readable deltas: Differ, ndiff and restore
########################################################################


def IS_LINE_JUNK(
    line: str,
    pat: Callable[[str], object | None] = re.compile(r"\s*(?:#\s*)?$").match,
) -> bool:
    r"""Return True if `line` is blank or has nothing on it but a single "#".

    `pat` is not part of the documented interface.

    >>> IS_LINE_JUNK("\n"), IS_LINE_JUNK("  #   \n"), IS_LINE_JUNK("hello\n")
    (True, True, False)
    """
    return pat(line) is not None


def IS_CHARACTER_JUNK(ch: str, ws: str = " \t") -> bool:
    r"""Return True if `ch` is a space or a tab.

    `ws` is not part of the documented interface.

    >>> IS_CHARACTER_JUNK(" "), IS_CHARACTER_JUNK("\t"), IS_CHARACTER_JUNK("\n")
    (True, True, False)
    """
    return ch in ws


def _keep_original_ws(line: str, guide: str) -> str:
    """Put the whitespace of `line` back where `guide` is blank.

    A guide lines up with the line above it only if both have tabs in the same places.
    """
    return "".join(
        char if mark == " " and char.isspace() else mark
        for char, mark in zip(line, guide)
    )


# What a "? " guide shows under the characters of a and b that an edit touches.
_GUIDE_MARKS: dict[_Tag, tuple[str, str]] = {
    "replace": ("^", "^"),
    "delete": ("-", ""),
    "insert": ("", "+"),
    "equal": (" ", " "),
}


class Differ:
    r"""Compares texts line by line and produces a readable delta.

    Every line of a delta starts with a two-character code:

    ======  ============================================
    "- "    The line is only in the first text.
    "+ "    The line is only in the second text.
    "  "    The line is in both texts.
    "? "    The line is a guide and is in neither text.
    ======  ============================================

    Guides point at what changed between two similar lines.  They can be confusing if the
    lines contain tabs.

    The delta is not always the shortest one possible.  Short deltas tend to be harder to
    read, because they match up lines that are only equal by accident.

    >>> text1 = '''  1. Beautiful is better than ugly.
    ...   2. Explicit is better than implicit.
    ...   3. Simple is better than complex.
    ...   4. Complex is better than complicated.
    ... '''.splitlines(keepends=True)
    >>> text2 = '''  1. Beautiful is better than ugly.
    ...   3.   Simple is better than complex.
    ...   4. Complicated is better than complex.
    ...   5. Flat is better than nested.
    ... '''.splitlines(keepends=True)
    >>> print("".join(Differ().compare(text1, text2)), end="")
        1. Beautiful is better than ugly.
    -   2. Explicit is better than implicit.
    -   3. Simple is better than complex.
    +   3.   Simple is better than complex.
    ?     ++
    -   4. Complex is better than complicated.
    ?            ^                     ---- ^
    +   4. Complicated is better than complex.
    ?           ++++ ^                      ^
    +   5. Flat is better than nested.
    """

    def __init__(
        self,
        linejunk: _JunkFilter | None = None,
        charjunk: _JunkFilter | None = None,
    ) -> None:
        """Create a differ, optionally with filters for junk.

        `linejunk` is called with a line and returns true if the line is junk.
        `IS_LINE_JUNK` is such a filter, but it is usually better to have none:
        `SequenceMatcher` already recognizes lines that are too common to be useful.

        `charjunk` is called with a character and returns true if the character is junk.
        `IS_CHARACTER_JUNK` is a good choice.  Newlines should not be junk.
        """
        self.linejunk = linejunk
        self.charjunk = charjunk

    def compare(self, a: Sequence[str], b: Sequence[str]) -> Iterator[str]:
        r"""Compare two lists of lines and yield the lines of the delta.

        If the lines end with newlines, as they do when they come from ``readlines()``,
        then so do the lines of the delta, and they are ready for ``writelines()``.

        >>> delta = Differ().compare(["one\n", "two\n"], ["one\n", "too\n"])
        >>> list(delta)
        ['  one\n', '- two\n', '?  ^\n', '+ too\n', '?  ^\n']
        """
        matcher = SequenceMatcher(self.linejunk, a, b)
        for tag, alo, ahi, blo, bhi in matcher.get_opcodes():
            if tag == "replace":
                yield from self._fancy_replace(a, alo, ahi, b, blo, bhi)
            elif tag == "delete":
                yield from self._dump("-", a, alo, ahi)
            elif tag == "insert":
                yield from self._dump("+", b, blo, bhi)
            elif tag == "equal":
                yield from self._dump(" ", a, alo, ahi)
            else:
                raise ValueError(f"unknown tag {tag!r}")

    def _dump(self, tag: str, x: Sequence[object], lo: int, hi: int) -> Iterator[str]:
        """Yield the lines ``x[lo:hi]``, all with the same tag."""
        for i in range(lo, hi):
            yield f"{tag} {x[i]!s}"

    def _plain_replace(
        self, a: Sequence[str], alo: int, ahi: int, b: Sequence[str], blo: int, bhi: int
    ) -> Iterator[str]:
        """Yield one block of lines as deleted and the other one as added."""
        deleted = self._dump("-", a, alo, ahi)
        added = self._dump("+", b, blo, bhi)
        # The shorter block goes first, so that it is still in view next to the longer one.
        if bhi - blo < ahi - alo:
            yield from added
            yield from deleted
        else:
            yield from deleted
            yield from added

    def _fancy_replace(
        self, a: Sequence[str], alo: int, ahi: int, b: Sequence[str], blo: int, bhi: int
    ) -> Iterator[str]:
        r"""Yield the delta for one block of lines that another block replaces.

        This looks for the two most similar lines, one from each block, and shows what
        changed inside them.  It then handles the lines before and after that pair in the
        same way.  This is a lot of work, but often worth it.

        >>> old, new = ["abcDefghiJkl\n"], ["abcdefGhijkl\n"]
        >>> print("".join(Differ()._fancy_replace(old, 0, 1, new, 0, 1)), end="")
        - abcDefghiJkl
        ?    ^  ^  ^
        + abcdefGhijkl
        ?    ^  ^  ^
        """
        # Two lines form a pair if their similarity ratio is at least `cutoff`.
        best_ratio, cutoff = 0.74, 0.75
        matcher = SequenceMatcher(self.charjunk)
        similar: tuple[int, int] | None = None
        identical: tuple[int, int] | None = None

        for j in range(blo, bhi):
            line_b = b[j]
            matcher.set_seq2(line_b)
            for i in range(alo, ahi):
                line_a = a[i]
                if line_a == line_b:
                    # Equal lines are only still unmatched here if they are junk or very
                    # common.  Settle for them if there are no similar lines.
                    if identical is None:
                        identical = i, j
                    continue
                matcher.set_seq1(line_a)
                # ratio() is slow, so let its quick upper bounds rule out most pairs.
                if (
                    matcher.real_quick_ratio() > best_ratio
                    and matcher.quick_ratio() > best_ratio
                    and matcher.ratio() > best_ratio
                ):
                    best_ratio, similar = matcher.ratio(), (i, j)

        if best_ratio < cutoff:
            similar = None
        pair = similar or identical
        if pair is None:
            yield from self._plain_replace(a, alo, ahi, b, blo, bhi)
            return
        pair_i, pair_j = pair

        yield from self._fancy_helper(a, alo, pair_i, b, blo, pair_j)

        line_a, line_b = a[pair_i], b[pair_j]
        if similar is None:
            yield "  " + line_a
        else:
            guide_a = guide_b = ""
            matcher.set_seqs(line_a, line_b)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                mark_a, mark_b = _GUIDE_MARKS[tag]
                guide_a += mark_a * (i2 - i1)
                guide_b += mark_b * (j2 - j1)
            yield from self._qformat(line_a, line_b, guide_a, guide_b)

        yield from self._fancy_helper(a, pair_i + 1, ahi, b, pair_j + 1, bhi)

    def _fancy_helper(
        self, a: Sequence[str], alo: int, ahi: int, b: Sequence[str], blo: int, bhi: int
    ) -> Iterator[str]:
        """Yield the delta for two blocks of lines, either of which can be empty."""
        if alo < ahi and blo < bhi:
            yield from self._fancy_replace(a, alo, ahi, b, blo, bhi)
        else:
            yield from self._dump("-", a, alo, ahi)
            yield from self._dump("+", b, blo, bhi)

    def _qformat(
        self, aline: str, bline: str, atags: str, btags: str
    ) -> Iterator[str]:
        r"""Yield two similar lines, each followed by its guide unless that is blank.

        >>> lines = Differ()._qformat("\tabcDef\n", "\tabcdefG\n", "    ^   ", "    ^  + ")
        >>> list(lines)
        ['- \tabcDef\n', '? \t   ^\n', '+ \tabcdefG\n', '? \t   ^  +\n']
        """
        atags = _keep_original_ws(aline, atags).rstrip()
        btags = _keep_original_ws(bline, btags).rstrip()

        yield "- " + aline
        if atags:
            yield f"? {atags}\n"

        yield "+ " + bline
        if btags:
            yield f"? {btags}\n"


def ndiff(
    a: Sequence[str],
    b: Sequence[str],
    linejunk: _JunkFilter | None = None,
    charjunk: _JunkFilter | None = IS_CHARACTER_JUNK,
) -> Iterator[str]:
    r"""Compare two lists of lines and return an iterator over the lines of the delta.

    See `Differ` for the format of the delta and for what the junk filters do.

    >>> diff = ndiff("one\ntwo\nthree\n".splitlines(keepends=True),
    ...              "ore\ntree\nemu\n".splitlines(keepends=True))
    >>> print("".join(diff), end="")
    - one
    ?  ^
    + ore
    ?  ^
    - two
    - three
    ?  -
    + tree
    + emu
    """
    return Differ(linejunk, charjunk).compare(a, b)


def restore(delta: Iterable[str], which: int) -> Iterator[str]:
    r"""Yield the lines of one of the two texts that a delta was made from.

    `delta` comes from `ndiff` or `Differ.compare`.  `which` is 1 for the first text and 2
    for the second.

    >>> diff = list(ndiff(["one\n", "two\n"], ["one\n", "three\n"]))
    >>> list(restore(diff, 1))
    ['one\n', 'two\n']
    >>> list(restore(diff, 2))
    ['one\n', 'three\n']
    """
    try:
        code = {1: "- ", 2: "+ "}[int(which)]
    except KeyError:
        raise ValueError(
            f"unknown delta choice (must be 1 or 2): {which!r}"
        ) from None
    for line in delta:
        if line[:2] in ("  ", code):
            yield line[2:]


########################################################################
# Unified and context diffs
########################################################################


def _check_types(a: Sequence[object], b: Sequence[object], *args: object) -> None:
    """Raise a TypeError unless the lines and all other arguments are strings.

    Without this check, bytes would end up in the output as text such as "b'old.txt'".
    """
    # Checking the first line of each file catches mixed-up types without the cost of
    # looking at every line.
    for lines in (a, b):
        if lines and not isinstance(lines[0], str):
            raise TypeError(
                "lines to compare must be str, "
                f"not {type(lines[0]).__name__} ({lines[0]!r})"
            )
    for arg in args:
        if not isinstance(arg, str):
            raise TypeError(f"all arguments must be str, not: {arg!r}")


def _file_header(code: str, name: str, date: str, lineterm: str) -> str:
    """Return a header line that gives the name of a file and, if known, its date."""
    if date:
        return f"{code} {name}\t{date}{lineterm}"
    return f"{code} {name}{lineterm}"


def _format_range_unified(start: int, stop: int) -> str:
    """Return the lines ``[start:stop]`` in the notation of unified diffs."""
    length = stop - start
    if length == 1:
        return f"{start + 1}"
    # Line numbers start at 1.  An empty range names the line before it.
    first = start + 1 if length else start
    return f"{first},{length}"


def unified_diff(
    a: Sequence[str],
    b: Sequence[str],
    fromfile: str = "",
    tofile: str = "",
    fromfiledate: str = "",
    tofiledate: str = "",
    n: int = 3,
    lineterm: str = "\n",
) -> Iterator[str]:
    r"""Compare two lists of lines and yield the lines of a unified diff.

    `fromfile` and `tofile` are the names to show in the header, and `fromfiledate` and
    `tofiledate` are modification times, normally in ISO 8601 format.  All of them can be
    left out.  `n` is the number of unchanged lines to show around each change.

    The header lines end with `lineterm`.  Pass ``lineterm=""`` if your own lines do not
    end with a newline.  Identical inputs give no output at all.

    >>> old, new = ["one", "two", "three", "four"], ["zero", "one", "tree", "four"]
    >>> for line in unified_diff(old, new, "old.txt", "new.txt", lineterm=""):
    ...     print(line)
    --- old.txt
    +++ new.txt
    @@ -1,4 +1,4 @@
    +zero
     one
    -two
    -three
    +tree
     four
    """
    _check_types(a, b, fromfile, tofile, fromfiledate, tofiledate, lineterm)
    started = False
    for group in SequenceMatcher(None, a, b).get_grouped_opcodes(n):
        if not started:
            started = True
            yield _file_header("---", fromfile, fromfiledate, lineterm)
            yield _file_header("+++", tofile, tofiledate, lineterm)

        first, last = group[0], group[-1]
        range_a = _format_range_unified(first[1], last[2])
        range_b = _format_range_unified(first[3], last[4])
        yield f"@@ -{range_a} +{range_b} @@{lineterm}"

        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for line in a[i1:i2]:
                    yield " " + line
                continue
            if tag in ("replace", "delete"):
                for line in a[i1:i2]:
                    yield "-" + line
            if tag in ("replace", "insert"):
                for line in b[j1:j2]:
                    yield "+" + line


def _format_range_context(start: int, stop: int) -> str:
    """Return the lines ``[start:stop]`` in the notation of context diffs."""
    length = stop - start
    # Line numbers start at 1.  An empty range names the line before it.
    first = start + 1 if length else start
    if length <= 1:
        return f"{first}"
    return f"{first},{stop}"


_CONTEXT_CODES: dict[_Tag, str] = {
    "replace": "! ",
    "delete": "- ",
    "insert": "+ ",
    "equal": "  ",
}


def context_diff(
    a: Sequence[str],
    b: Sequence[str],
    fromfile: str = "",
    tofile: str = "",
    fromfiledate: str = "",
    tofiledate: str = "",
    n: int = 3,
    lineterm: str = "\n",
) -> Iterator[str]:
    r"""Compare two lists of lines and yield the lines of a context diff.

    The arguments are those of `unified_diff`.

    >>> old, new = ["one", "two", "three", "four"], ["zero", "one", "tree", "four"]
    >>> for line in context_diff(old, new, "old.txt", "new.txt", lineterm=""):
    ...     print(line)
    *** old.txt
    --- new.txt
    ***************
    *** 1,4 ****
      one
    ! two
    ! three
      four
    --- 1,4 ----
    + zero
      one
    ! tree
      four
    """
    _check_types(a, b, fromfile, tofile, fromfiledate, tofiledate, lineterm)
    started = False
    for group in SequenceMatcher(None, a, b).get_grouped_opcodes(n):
        if not started:
            started = True
            yield _file_header("***", fromfile, fromfiledate, lineterm)
            yield _file_header("---", tofile, tofiledate, lineterm)

        first, last = group[0], group[-1]
        tags = {opcode[0] for opcode in group}
        yield "***************" + lineterm

        # The lines of a file are left out if nothing in them has changed.
        yield f"*** {_format_range_context(first[1], last[2])} ****{lineterm}"
        if tags & {"replace", "delete"}:
            for tag, i1, i2, _, _ in group:
                if tag != "insert":
                    for line in a[i1:i2]:
                        yield _CONTEXT_CODES[tag] + line

        yield f"--- {_format_range_context(first[3], last[4])} ----{lineterm}"
        if tags & {"replace", "insert"}:
            for tag, _, _, j1, j2 in group:
                if tag != "delete":
                    for line in b[j1:j2]:
                        yield _CONTEXT_CODES[tag] + line


def _decode_ascii(data: bytes | bytearray) -> str:
    """Turn bytes into text that ``encode("ascii", "surrogateescape")`` turns back."""
    try:
        return data.decode("ascii", "surrogateescape")
    except AttributeError as error:
        raise TypeError(
            f"all arguments must be bytes, not {type(data).__name__} ({data!r})"
        ) from error


def diff_bytes(
    dfunc: Callable[
        [Sequence[str], Sequence[str], str, str, str, str, int, str], Iterable[str]
    ],
    a: Iterable[bytes | bytearray],
    b: Iterable[bytes | bytearray],
    fromfile: bytes | bytearray = b"",
    tofile: bytes | bytearray = b"",
    fromfiledate: bytes | bytearray = b"",
    tofiledate: bytes | bytearray = b"",
    n: int = 3,
    lineterm: bytes | bytearray = b"\n",
) -> Iterator[bytes]:
    r"""Compare two lists of lines of bytes and yield the diff as bytes.

    Use this for files whose encoding is unknown or inconsistent.  `dfunc` does the work and
    is normally `unified_diff` or `context_diff`.  It gets the bytes as text, without any
    loss, and its output is turned back into bytes.

    The other arguments are those of `unified_diff`, but all except `n` must be bytes.

    >>> list(diff_bytes(unified_diff, [b"caf\xe9"], [b"caf\xc3\xa9"], lineterm=b""))
    [b'--- ', b'+++ ', b'@@ -1 +1 @@', b'-caf\xe9', b'+caf\xc3\xa9']
    """
    lines = dfunc(
        [_decode_ascii(line) for line in a],
        [_decode_ascii(line) for line in b],
        _decode_ascii(fromfile),
        _decode_ascii(tofile),
        _decode_ascii(fromfiledate),
        _decode_ascii(tofiledate),
        n,
        _decode_ascii(lineterm),
    )
    for line in lines:
        yield line.encode("ascii", "surrogateescape")


########################################################################
# Side-by-side rows
########################################################################

# HtmlDiff works on rows, which pair a line of the old text with a line of the new text.
#
# Each line comes with its line number.  In the text, "\0+", "\0-" and "\0^" mark the start
# of something that was added, deleted or changed, and "\1" marks the end of it.  Escaping
# the text for HTML does not affect these characters.
_NumberedLine = tuple[int | str, str]
_Row = tuple[_NumberedLine, _NumberedLine, bool]  # The flag tells if the row has changes.
_HalfRow = tuple[_NumberedLine | None, _NumberedLine | None, bool]
_Separator = tuple[None, None, None]  # Stands for rows that were left out.

# Fills up the side that has no line for a row.
_FILLER: _NumberedLine = ("", "\n")

_GUIDE_RUN = re.compile(r"\++|-+|\^+")


def _mark_line(line: str, mark: str) -> str:
    """Return the text of a delta line, marked from start to end."""
    # An empty line gets a space, because the mark would not be visible otherwise.
    return f"\0{mark}{line[2:] or ' '}\1"


def _mark_changes(line: str, guide: str) -> str:
    """Return the text of a delta line, marked wherever its guide points."""
    # Go from right to left, so that the positions still to come stay valid.
    for run in reversed(list(_GUIDE_RUN.finditer(guide))):
        start, end = run.span()
        mark = guide[start]
        line = f"{line[:start]}\0{mark}{line[start:end]}\1{line[end:]}"
    return line[2:]


def _half_rows(delta: Iterator[str]) -> Iterator[_HalfRow]:
    """Turn an `ndiff` delta into lines for the two sides of a row.

    A line that was added or deleted comes on its own, with None for the other side.  The
    sides can get out of step within a block of changes, but fillers make up for that at
    the end of the block.
    """
    lines: list[str] = []
    from_number = to_number = 0
    surplus = 0  # How many more lines the "to" side has had in this block of changes.

    while True:
        # The codes of the next four lines are enough to tell what to do.
        while len(lines) < 4:
            lines.append(next(delta, "X"))  # "X" is the code for the end of the delta.
        codes = "".join([line[0] for line in lines])

        if codes.startswith(" "):
            text = lines.pop(0)[2:]
            from_number += 1
            to_number += 1
            yield (from_number, text), (to_number, text), False
            continue

        if codes.startswith(("-?+", "-+?")):
            # Two similar lines.  At least one of them is followed by a guide.
            old = lines.pop(0)
            old_guide = lines.pop(0) if lines[0].startswith("?") else ""
            new = lines.pop(0)
            new_guide = lines.pop(0) if lines and lines[0].startswith("?") else ""
            from_number += 1
            to_number += 1
            yield (
                (from_number, _mark_changes(old, old_guide)),
                (to_number, _mark_changes(new, new_guide)),
                True,
            )
            continue

        # A block of changes ends before an unchanged line, and before a deleted line that
        # goes with a single added one.  It goes on if several lines for the other side are
        # still to come ("--++" and "+--"), because those fill up the gap.
        half_row: _HalfRow | None = None
        if codes.startswith("-"):
            from_number += 1
            half_row = (from_number, _mark_line(lines.pop(0), "-")), None, True
            surplus -= 1
            at_end = codes.startswith(("- ", "--+", "--?+"))
            at_end = at_end and not codes.startswith("--++")
        elif codes.startswith("+"):
            to_number += 1
            half_row = None, (to_number, _mark_line(lines.pop(0), "+")), True
            surplus += 1
            at_end = codes.startswith(("+ ", "+-")) and not codes.startswith("+--")
        else:
            at_end = True

        if at_end:
            for _ in range(surplus):
                yield _FILLER, None, True
            for _ in range(-surplus):
                yield None, _FILLER, True
            surplus = 0
        if half_row is None:
            return
        yield half_row


def _whole_rows(half_rows: Iterable[_HalfRow]) -> Iterator[_Row]:
    """Combine lines for either side, in the order in which they come, into rows."""
    waiting_from: deque[tuple[_NumberedLine, bool]] = deque()
    waiting_to: deque[tuple[_NumberedLine, bool]] = deque()
    for from_line, to_line, changed in half_rows:
        if from_line is not None:
            waiting_from.append((from_line, changed))
        if to_line is not None:
            waiting_to.append((to_line, changed))
        if waiting_from and waiting_to:
            from_line, from_changed = waiting_from.popleft()
            to_line, to_changed = waiting_to.popleft()
            yield from_line, to_line, from_changed or to_changed


def _rows_near_changes(
    rows: Iterator[_Row], context: int
) -> Iterator[_Row | _Separator]:
    """Yield only rows with changes and up to `context` rows before and after each.

    A separator takes the place of rows that were left out before a change.
    """
    capacity = context + 1  # The change itself and the rows before it.
    while True:
        # Hold rows back until there is a change.  Only the last few of them matter, so
        # each new row overwrites the oldest one.
        held: list[Any] = [None] * capacity
        count = 0
        for row in rows:
            held[count % capacity] = row
            count += 1
            if row[2]:
                break
        else:
            return

        if count > capacity:
            yield None, None, None
            oldest = count % capacity
            yield from held[oldest:] + held[:oldest]
        else:
            yield from held[:count]

        # Another change among the rows that follow makes for more context.
        remaining = context
        while remaining:
            next_row = next(rows, None)
            if next_row is None:
                return
            remaining = context if next_row[2] else remaining - 1
            yield next_row


def _mdiff(
    fromlines: Sequence[str],
    tolines: Sequence[str],
    context: int | None = None,
    linejunk: _JunkFilter | None = None,
    charjunk: _JunkFilter | None = IS_CHARACTER_JUNK,
) -> Iterator[_Row | _Separator]:
    r"""Compare two lists of lines and yield the rows of a side-by-side diff.

    Each row is a tuple of a line of `fromlines`, a line of `tolines`, and a flag that tells
    if they differ.  The lines have the form ``(line number, marked-up text)``.

    If `context` is not None, only rows with changes and that many rows around them are
    included, and ``(None, None, None)`` stands for the rows left out before a change.

    The junk filters are passed on to `ndiff`.

    >>> list(_mdiff(["one", "color"], ["one", "colour"], context=0))
    [(None, None, None), ((2, 'color'), (2, 'colo\x00+u\x01r'), True)]
    """
    rows = _whole_rows(_half_rows(ndiff(fromlines, tolines, linejunk, charjunk)))
    if context is None:
        yield from rows
    else:
        yield from _rows_near_changes(rows, context)


########################################################################
# HTML
########################################################################

_file_template = """
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"
          "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">

<html>

<head>
    <meta http-equiv="Content-Type"
          content="text/html; charset=%(charset)s" />
    <title></title>
    <style type="text/css">%(styles)s
    </style>
</head>

<body>
    %(table)s%(legend)s
</body>

</html>"""

_styles = """
        table.diff {font-family: Menlo, Consolas, Monaco, Liberation Mono, Lucida Console, monospace; border:medium}
        .diff_header {background-color:#e0e0e0}
        td.diff_header {text-align:right}
        .diff_next {background-color:#c0c0c0}
        .diff_add {background-color:#aaffaa}
        .diff_chg {background-color:#ffff77}
        .diff_sub {background-color:#ffaaaa}"""

_table_template = """
    <table class="diff" id="difflib_chg_%(prefix)s_top"
           cellspacing="0" cellpadding="0" rules="groups" >
        <colgroup></colgroup> <colgroup></colgroup> <colgroup></colgroup>
        <colgroup></colgroup> <colgroup></colgroup> <colgroup></colgroup>
        %(header_row)s
        <tbody>
%(data_rows)s        </tbody>
    </table>"""

_legend = """
    <table class="diff" summary="Legends">
        <tr> <th colspan="2"> Legends </th> </tr>
        <tr> <td> <table border="" summary="Colors">
                      <tr><th> Colors </th> </tr>
                      <tr><td class="diff_add">&nbsp;Added&nbsp;</td></tr>
                      <tr><td class="diff_chg">Changed</td> </tr>
                      <tr><td class="diff_sub">Deleted</td> </tr>
                  </table></td>
             <td> <table border="" summary="Links">
                      <tr><th colspan="2"> Links </th> </tr>
                      <tr><td>(f)irst change</td> </tr>
                      <tr><td>(n)ext change</td> </tr>
                      <tr><td>(t)op</td> </tr>
                  </table></td> </tr>
    </table>"""


class HtmlDiff:
    """Shows two texts side by side in HTML, with the changes highlighted.

    `make_table` returns just the table, and `make_file` returns a complete HTML file.  Both
    show either the whole texts or only the changes with some context.

    >>> table = HtmlDiff().make_table(["x < 1"], ["x < 2"])
    >>> '<span class="diff_chg">1</span>' in table, "x&nbsp;&lt;&nbsp;" in table
    (True, True)
    """

    # Subclasses can replace these to change the look of the result.
    _file_template = _file_template
    _styles = _styles
    _table_template = _table_template
    _legend = _legend

    # Tables are numbered, so that the links in one never lead to another.
    _default_prefix = 0

    def __init__(
        self,
        tabsize: int = 8,
        wrapcolumn: int | None = None,
        linejunk: _JunkFilter | None = None,
        charjunk: _JunkFilter | None = IS_CHARACTER_JUNK,
    ) -> None:
        """Set how to lay out and compare texts.

        `tabsize` is the distance between tab stops.  Lines longer than `wrapcolumn` are
        broken up, unless it is None.  The junk filters are passed on to `ndiff`.
        """
        self._tabsize = tabsize
        self._wrapcolumn = wrapcolumn
        self._linejunk = linejunk
        self._charjunk = charjunk

    def make_file(
        self,
        fromlines: Sequence[str],
        tolines: Sequence[str],
        fromdesc: str = "",
        todesc: str = "",
        context: bool = False,
        numlines: int = 5,
        *,
        charset: str = "utf-8",
    ) -> str:
        """Compare two lists of lines and return an HTML file with the result.

        `charset` is the encoding that the file declares.  Characters that it does not have
        are written as character references.  The other arguments are those of `make_table`.
        """
        document = self._file_template % {
            "styles": self._styles,
            "legend": self._legend,
            "table": self.make_table(
                fromlines, tolines, fromdesc, todesc, context=context, numlines=numlines
            ),
            "charset": charset,
        }
        return document.encode(charset, "xmlcharrefreplace").decode(charset)

    def make_table(
        self,
        fromlines: Sequence[str],
        tolines: Sequence[str],
        fromdesc: str = "",
        todesc: str = "",
        context: bool = False,
        numlines: int = 5,
    ) -> str:
        """Compare two lists of lines and return an HTML table with the result.

        `fromdesc` and `todesc` are column headers.  They are inserted as they are, so they
        can contain HTML, and text from elsewhere must be escaped first.  The lines
        themselves are always escaped.

        If `context` is true, only changes and `numlines` lines around them are shown.
        Otherwise the whole texts are shown, and a "next" link leads to a point `numlines`
        lines above the next change.

        Newlines at the end of lines are removed before the comparison, so a change in
        those does not show up.
        """
        self._make_prefix()

        fromlines, tolines = self._tab_newline_replace(fromlines, tolines)
        rows = _mdiff(
            fromlines,
            tolines,
            numlines if context else None,
            linejunk=self._linejunk,
            charjunk=self._charjunk,
        )
        if self._wrapcolumn:
            rows = self._line_wrapper(rows)
        fromlist, tolist, flaglist = self._collect_lines(rows)
        fromlist, tolist, flaglist, next_href, next_id = self._convert_flags(
            fromlist, tolist, flaglist, context, numlines
        )

        data_rows = []
        for i, flag in enumerate(flaglist):
            if flag is not None:
                data_rows.append(
                    f'            <tr><td class="diff_next"{next_id[i]}>{next_href[i]}</td>'
                    f"{fromlist[i]}"
                    f'<td class="diff_next">{next_href[i]}</td>'
                    f"{tolist[i]}</tr>\n"
                )
            elif i > 0:
                # A separator starts a new section, which the first row does not need.
                data_rows.append("        </tbody>        \n        <tbody>\n")

        header_row = ""
        if fromdesc or todesc:
            header_row = (
                "<thead><tr>"
                '<th class="diff_next"><br /></th>'
                f'<th colspan="2" class="diff_header">{fromdesc}</th>'
                '<th class="diff_next"><br /></th>'
                f'<th colspan="2" class="diff_header">{todesc}</th>'
                "</tr></thead>"
            )

        table = self._table_template % {
            "data_rows": "".join(data_rows),
            "header_row": header_row,
            "prefix": self._prefix[1],
        }
        return (
            table.replace("\0+", '<span class="diff_add">')
            .replace("\0-", '<span class="diff_sub">')
            .replace("\0^", '<span class="diff_chg">')
            .replace("\1", "</span>")
            .replace("\t", "&nbsp;")
        )

    def _make_prefix(self) -> None:
        """Choose the prefixes for the ids in a new table."""
        number = HtmlDiff._default_prefix
        HtmlDiff._default_prefix += 1
        self._prefix = [f"from{number}_", f"to{number}_"]

    def _tab_newline_replace(
        self, fromlines: Iterable[str], tolines: Iterable[str]
    ) -> tuple[list[str], list[str]]:
        """Expand tabs and remove newlines at the end of lines.

        Tabs expand to several tab characters instead of spaces.  That way, a change from
        tabs to spaces or back still shows up.  `make_table` turns them into blanks.
        """

        def expand_tabs(line: str) -> str:
            # Real spaces step aside while expandtabs() adds spaces of its own.
            line = line.replace(" ", "\0").expandtabs(self._tabsize)
            return line.replace(" ", "\t").replace("\0", " ").rstrip("\n")

        return (
            [expand_tabs(line) for line in fromlines],
            [expand_tabs(line) for line in tolines],
        )

    def _line_wrapper(
        self, diffs: Iterable[_Row | _Separator]
    ) -> Iterator[_Row | _Separator]:
        """Break up lines that are too long, which can turn one row into several."""
        for from_line, to_line, flag in diffs:
            if from_line is None or to_line is None or flag is None:
                yield None, None, None
                continue
            from_pieces: list[_NumberedLine] = []
            to_pieces: list[_NumberedLine] = []
            self._split_line(from_pieces, *from_line)
            self._split_line(to_pieces, *to_line)
            filler: _NumberedLine = ("", " ")
            for from_piece, to_piece in zip_longest(
                from_pieces, to_pieces, fillvalue=filler
            ):
                yield from_piece, to_piece, flag

    def _split_line(
        self, data_list: list[_NumberedLine], line_num: int | str, text: str
    ) -> None:
        """Break up `text` at the wrap column and add the pieces to `data_list`.

        The first piece keeps the line number, and the others have ">" in its place.
        """
        width = self._wrapcolumn
        assert width is not None
        # A marked stretch has three characters that do not show: "\0", the mark, and "\1".
        if len(text) - 3 * text.count("\0") <= width:
            data_list.append((line_num, text))
            return

        # Find the end of the first piece, and the mark that applies there, if any.
        end = visible = 0
        mark = ""
        while visible < width and end < len(text):
            if text[end] == "\0":
                mark = text[end + 1]
                end += 2
            elif text[end] == "\1":
                mark = ""
                end += 1
            else:
                end += 1
                visible += 1

        piece, rest = text[:end], text[end:]
        if mark:
            # Each piece goes into a table cell of its own and needs its own marks.
            piece = f"{piece}\1"
            rest = f"\0{mark}{rest}"
        data_list.append((line_num, piece))
        self._split_line(data_list, ">", rest)

    def _collect_lines(
        self, diffs: Iterable[_Row | _Separator]
    ) -> tuple[list[str | None], list[str | None], list[bool | None]]:
        """Return the cells for each side as HTML, and the flags, all as separate lists.

        Separators become None in all three lists.
        """
        fromlist: list[str | None] = []
        tolist: list[str | None] = []
        flaglist: list[bool | None] = []
        for from_line, to_line, flag in diffs:
            if from_line is None or to_line is None:
                fromlist.append(None)
                tolist.append(None)
            else:
                fromlist.append(self._format_line(0, flag, *from_line))
                tolist.append(self._format_line(1, flag, *to_line))
            flaglist.append(flag)
        return fromlist, tolist, flaglist

    def _format_line(
        self, side: int, flag: bool | None, linenum: int | str, text: str
    ) -> str:
        """Return the HTML cells for a line number and its text.

        `side` is 0 for the old text and 1 for the new one.  `flag` tells if the row has
        changes, which makes no difference here.
        """
        # Fillers and the later pieces of a long line have no line number of their own.
        cell_id = ""
        if isinstance(linenum, int):
            cell_id = f' id="{self._prefix[side]}{linenum}"'
        text = text.replace("&", "&amp;").replace(">", "&gt;").replace("<", "&lt;")
        text = text.replace(" ", "&nbsp;").rstrip()
        return (
            f'<td class="diff_header"{cell_id}>{linenum}</td>'
            f'<td nowrap="nowrap">{text}</td>'
        )

    def _convert_flags(
        self,
        fromlist: list[str | None],
        tolist: list[str | None],
        flaglist: list[bool | None],
        context: bool,
        numlines: int,
    ) -> tuple[
        list[str | None], list[str | None], list[bool | None], list[str], list[str]
    ]:
        """Work out the links that lead from one change to the next.

        Returns the three lists, then the link for each row, then the id for each row.  If
        there are no rows at all, the lists that come back have one that says so.
        """
        name = f"difflib_chg_{self._prefix[1]}"
        next_id = [""] * len(flaglist)
        next_href = [""] * len(flaglist)
        changes = 0
        last_change = 0
        in_change = False
        for i, flag in enumerate(flaglist):
            if flag and not in_change:
                # The link to a change leads to a few rows above it.
                next_id[max(0, i - numlines)] = f' id="{name}_{changes}"'
                changes += 1
                next_href[i] = f'<a href="#{name}_{changes}">n</a>'
                last_change = i
            in_change = bool(flag)

        if not flaglist:
            flaglist = [False]
            next_id = [""]
            next_href = [""]
            message = "No Differences Found" if context else "Empty File"
            fromlist = tolist = [f"<td></td><td>&nbsp;{message}&nbsp;</td>"]

        if not flaglist[0]:
            next_href[0] = f'<a href="#{name}_0">f</a>'
        # There is nothing after the last change, so its link leads back to the top.
        next_href[last_change] = f'<a href="#{name}_top">t</a>'

        return fromlist, tolist, flaglist, next_href, next_id
