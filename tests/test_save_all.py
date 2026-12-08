"""Save All shows each document it asks about only while asking.

A document that needs a file name (never saved, or imported from another
format) is shown and selected so the user sees what the dialog is for. Left
shown, every following redraw drew one more spectrum and Save All slowed down
document by document. mainFrame.showDocumentWhileAsking is driven on a stand-in
frame that keeps the rules of the real one: a hidden document can't be
selected, and toggling visibility forgets the solo state.
"""

from types import SimpleNamespace
from typing import Any, cast

import pytest

main_frame = pytest.importorskip("gui.main_frame", reason="GUI stack (wx) not available")


class Panel:
    def __init__(self, frame):
        self.frame = frame

    def selectDocument(self, docIndex):
        if docIndex is not None and not self.frame.documents[docIndex].visible:
            return
        self.frame.currentDocument = docIndex


class Frame:
    def __init__(self, visible, current):
        self.documents = [SimpleNamespace(visible=v) for v in visible]
        self.currentDocument: int | None = current
        self.documentsPanel = Panel(self)
        self.documentsSoloCurrent: int | None = None
        self.documentsSoloPrevious = {}

    def onDocumentEnable(self, docIndex):
        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}
        self.documents[docIndex].visible = not self.documents[docIndex].visible
        if docIndex == self.currentDocument:
            self.documentsPanel.selectDocument(None)

    def load(self, visible=True):
        """Open a document as onDocumentLoaded does."""
        self.documentsSoloCurrent = None
        self.documentsSoloPrevious = {}
        self.documents.append(SimpleNamespace(visible=visible, dirty=True))
        self.documentsPanel.selectDocument(len(self.documents) - 1)

    def indexOfDocument(self, document):
        return main_frame.mainFrame.indexOfDocument(cast(Any, self), document)

    def showDocumentWhileAsking(self, docIndex):
        return main_frame.mainFrame.showDocumentWhileAsking(cast(Any, self), docIndex)

    def shown(self):
        return [document.visible for document in self.documents]


def test_a_hidden_document_is_shown_only_while_asked_about():
    frame = Frame(visible=[True, False, False], current=0)

    restore = frame.showDocumentWhileAsking(1)
    assert frame.shown() == [True, True, False]
    assert frame.currentDocument == 1

    restore()
    assert frame.shown() == [True, False, False]
    assert frame.currentDocument == 0


def test_asking_about_every_document_leaves_the_view_as_it_was():
    frame = Frame(visible=[False, True, False, False], current=1)

    for docIndex in range(len(frame.documents)):
        frame.showDocumentWhileAsking(docIndex)()

    assert frame.shown() == [False, True, False, False]
    assert frame.currentDocument == 1


def test_a_shown_document_stays_shown_and_no_selection_comes_back_as_none():
    frame = Frame(visible=[True, True], current=None)

    restore = frame.showDocumentWhileAsking(1)
    assert frame.currentDocument == 1

    restore()
    assert frame.shown() == [True, True]
    assert frame.currentDocument is None


def test_the_current_document_is_asked_about_as_it_is():
    frame = Frame(visible=[True, True], current=1)

    restore = frame.showDocumentWhileAsking(1)
    restore()

    assert frame.shown() == [True, True]
    assert frame.currentDocument == 1


def test_the_solo_state_survives():
    frame = Frame(visible=[True, False], current=0)
    frame.documentsSoloCurrent = 0
    frame.documentsSoloPrevious = {0: True, 1: True}

    frame.showDocumentWhileAsking(1)()

    assert frame.documentsSoloCurrent == 0
    assert frame.documentsSoloPrevious == {0: True, 1: True}


def test_a_document_opened_while_asking_keeps_its_selection_and_the_solo_state_stays_cleared():
    frame = Frame(visible=[True, False], current=0)
    frame.documentsSoloCurrent = 0
    frame.documentsSoloPrevious = {0: True, 1: False}

    restore = frame.showDocumentWhileAsking(1)
    frame.load()  # handed over by another launch while the dialog waits
    restore()

    assert frame.shown() == [True, False, True]
    assert frame.currentDocument == 2
    assert frame.documentsSoloCurrent is None
    assert frame.documentsSoloPrevious == {}


def test_documents_replaced_while_asking_are_left_alone():
    frame = Frame(visible=[True, True, False], current=0)

    restore = frame.showDocumentWhileAsking(2)
    frame.documents[:] = []  # a session replaced them
    frame.currentDocument = None
    frame.load()
    restore()

    assert frame.shown() == [True]
    assert frame.currentDocument == 0


def test_save_all_skips_documents_closed_while_it_asks():
    frame = Frame(visible=[True, True, True], current=0)
    for document in frame.documents:
        document.dirty = True
    first, _, last = frame.documents
    saved = []

    def save(docIndex):
        document = frame.documents[docIndex]
        saved.append(document)
        if document is first:
            del frame.documents[1]  # closed while the first dialog waited
        return True

    stand_in = cast(Any, frame)
    stand_in.onDocumentSave = save
    main_frame.mainFrame.onDocumentSaveAll(stand_in)

    assert saved == [first, last]


def test_a_document_opened_while_hiding_the_shown_one_keeps_the_solo_state_cleared():
    frame = Frame(visible=[True, False], current=0)
    frame.documentsSoloCurrent = 0
    frame.documentsSoloPrevious = {0: True, 1: False}
    enable = frame.onDocumentEnable

    def enableAndYield(docIndex):
        enable(docIndex)
        if not frame.documents[docIndex].visible:
            frame.load()  # a panel refresh let a handover through

    frame.onDocumentEnable = enableAndYield
    restore = frame.showDocumentWhileAsking(1)
    restore()

    assert frame.shown() == [True, False, True]
    assert frame.documentsSoloCurrent is None
    assert frame.documentsSoloPrevious == {}
