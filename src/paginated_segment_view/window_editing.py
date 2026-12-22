# window_editing.py - host-level editing glue: eventFilter (Ctrl+A/C,

import paginated_document_view as pdv
from PySide6.QtCore import QEvent, Qt


class WindowEditingMixin:
    _NAV_FORWARD = (Qt.Key.Key_PageDown, Qt.Key.Key_Down)

    _NAV_BACKWARD = (Qt.Key.Key_PageUp, Qt.Key.Key_Up)

    def eventFilter(self, obj, event):
        # Z-a: Ctrl+wheel zoom captured at the VIEWPORT level (the
        if (
            obj is self.viewport()
            and event.type() == QEvent.Type.Wheel
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
        ):
            self.zoom_from_wheel(event.angleDelta().y())
            return True
        if obj is self._active_seg:
            if event.type() == QEvent.Type.KeyPress:
                if self._select_all_shortcut(event):
                    return True
                if self._copy_shortcut(event):
                    return True
                if self._delete_selection_shortcut(event):
                    return True
                if self._undo_redo_shortcut(event):
                    return True
                if self._boundary_nav(event):
                    return True
                self._group_edit_check(event)
                self._flow_edit_check(event)
                if event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
                    # v2: single-segment deletes go through the golden
                    self._watch_drain()
            elif event.type() == QEvent.Type.MouseButtonPress:
                # A plain click starts a fresh selection: drop the
                self._clear_foreign_selections()
        return super().eventFilter(obj, event)

    def _select_all_shortcut(self, event):
        """Ctrl+A selects the WHOLE document: every segment selects
        itself. The active overlay paints its own highlight; the
        canvas paints the rest (ctx.selections in paintEvent)."""
        if (
            event.modifiers() != Qt.KeyboardModifier.ControlModifier
            or event.key() != Qt.Key.Key_A
        ):
            return False
        for seg in self.store.segments:
            cursor = seg.textCursor()
            cursor.select(pdv.QTextCursor.SelectionType.Document)
            seg.setTextCursor(cursor)
        self.canvas.update()
        return True

    def _copy_shortcut(self, event):
        """Ctrl+C copies the cross-segment selection: every segment's
        selected text, in document order, joined with paragraph
        breaks (segment ends are paragraph boundaries)."""
        if (
            event.modifiers() != Qt.KeyboardModifier.ControlModifier
            or event.key() != Qt.Key.Key_C
        ):
            return False
        parts = []
        for seg in self.store.segments:
            text = seg.textCursor().selectedText()
            if text:
                parts.append(text.replace("\u2028", "\n"))
        if not parts:
            return False
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText("\n".join(parts))
        return True

    def _delete_selection_shortcut(self, event):
        """Apply Backspace, Delete or typed text to a cross-segment selection."""
        mods = event.modifiers()
        plain_delete = mods == Qt.KeyboardModifier.NoModifier and event.key() in (
            Qt.Key.Key_Backspace,
            Qt.Key.Key_Delete,
        )
        text = event.text()
        type_over = (
            bool(text)
            and text != "\b"
            and mods
            in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier)
        )
        if not (plain_delete or type_over):
            return False
        # protected mode: the active segment is read-only - every
        if self._active_seg is not None and self._active_seg.isReadOnly():
            return False
        holders = [s for s in self.store.segments if s.textCursor().hasSelection()]
        if type_over and len(holders) < 2:
            return False
        # Cold draft (field, 300k cold-heavy open): Ctrl+A cannot select
        if (
            plain_delete
            and len(holders) < 2
            and not (
                holders
                and any(self.store.is_cold(s) for s in self.store.segments)
            )
        ):
            return False
        active = None
        for s in holders:
            if s is self._active_seg:
                active = s
                break
        if active is None:
            active = holders[0]
        for s in holders:
            # record each segment's own delete on its own stack (D0 root
            s.document().setUndoRedoEnabled(True)
            cursor = s.textCursor()
            if type_over and s is active:
                cursor.beginEditBlock()
                cursor.removeSelectedText()
                cursor.insertText(text)
                cursor.endEditBlock()
            else:
                cursor.removeSelectedText()
            s.setTextCursor(cursor)
        self.canvas.update()
        self._collapse_if_all_empty()
        self._schedule_refill()
        return True

    def _collapse_if_all_empty(self):
        """Word behavior: deleting the WHOLE document leaves ONE page,
        not one page per segment. Retire the empty segments out of
        store.segments (objects + undo stacks stay alive in _group);
        one Ctrl+Z brings everything back."""
        segs = self.store.segments
        if len(segs) < 2:
            return
        # Note: characterCount() <= 1 never fired for an overwrite
        if not all(s.document().blockCount() == 1 for s in segs):
            return
        total_text = "".join(s.toPlainText().strip() for s in segs)
        if len(total_text) >= 80:
            return
        active = self._active_seg if self._active_seg in segs else segs[0]
        self._group = {"order": list(segs), "active": active}
        self._group_undo_pending = True
        self._group_redo_pending = False
        self.store.segments[:] = [active]
        self._apply_scene_rect()
        self.canvas.update()

    def _undo_redo_shortcut(self, event):
        """Group undo/redo while a whole-document delete is pending.
        Normal single-segment undo is NOT touched: it falls through to
        Qt's own undo (probe G2b key path). Only a pending group makes
        Ctrl+Z restore EVERY segment at once. wordflow: a live flow ledger
        makes Ctrl+Z/Ctrl+Y walk the (target, donor) pairs instead."""
        if event.modifiers() != Qt.KeyboardModifier.ControlModifier:
            return False
        if event.key() == Qt.Key.Key_Z:
            if self._group_undo_pending:
                self._group_restore(undo=True)
                return True
            if (
                self._flow_pairs
                and not self._flow_undone
                and self._active_seg is self._flow_pairs[0][0]
            ):
                self._flow_revert()
                return True
        if event.key() == Qt.Key.Key_Y:
            if self._group_redo_pending:
                self._group_restore(undo=False)
                return True
            if (
                self._flow_undone
                and self._flow_pairs
                and self._active_seg is self._flow_pairs[0][0]
            ):
                self._flow_reapply()
                return True
        return False

    def _group_restore(self, undo):
        group = self._group
        if group is None:
            return
        active = group["active"]
        # async: the ACTIVE segment restores synchronously (the user sees
        order = group["order"]
        self._restore_state = {
            "undo": undo,
            "order": order,
            "queue": [s for s in order if s is not active],
            "active": active,
        }

        if undo:
            # a segment cooled BEFORE the delete has no undo stack
            if self.store.is_cold(active):
                self.store.warm(active)
            else:
                cursor = active.textCursor()
                active.document().undo(cursor)
                active.setTextCursor(cursor)
            self.store.segments[:] = order
            self._group_undo_pending = False
            self._group_redo_pending = True
        else:
            if active.document().isRedoAvailable():
                cursor = active.textCursor()
                active.document().redo(cursor)
                active.setTextCursor(cursor)
            else:
                # cold-origin (restored via warm): re-delete = re-cool
                self.store.cool(active)
            self.store.segments[:] = [active]
            self._group_undo_pending = True
            self._group_redo_pending = False
        if getattr(self, "_restore_timer", None) is None:
            from PySide6.QtCore import QTimer

            self._restore_timer = QTimer(self)
            self._restore_timer.setInterval(0)
            self._restore_timer.timeout.connect(self._restore_slice)
        if not self._restore_timer.isActive():
            self._restore_timer.start()
        self._apply_scene_rect()
        self.canvas.update()
        self._position_active()
        self.ensureCursorVisible()

    def _restore_slice(self):
        state = getattr(self, "_restore_state", None)
        if state is None:
            self._restore_timer.stop()
            return

        queue = state["queue"]
        if not queue:
            self._restore_timer.stop()
            self._restore_state = None
            self._apply_scene_rect()
            self.canvas.update()
            self._position_active()
            return

        seg = queue.pop(0)
        if state["undo"]:
            # Cold-structural restore. A cold segment's
            if not self.store.is_cold(seg):
                seg.document().undo()
        else:
            if seg.document().isRedoAvailable():
                seg.document().redo()
            else:
                # cold-origin: the re-delete is a re-cool (same cache)
                self.store.cool(seg)

    def _group_edit_check(self, event):
        """A plain edit ABOVE the group delete means the group is no
        longer the stack top: clear the flags so Ctrl+Z behaves as a
        normal single-segment undo. Deleting nothing on an empty
        document adds no undo entry -- the group stays pending."""
        if not (self._group_undo_pending or self._group_redo_pending):
            return
        if event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            doc = self._active_seg.document() if self._active_seg else None
            if doc is not None and doc.blockCount() == 1 and doc.characterCount() <= 1:
                return

        text = event.text()
        editing = bool(text and text != "\b") or (
            event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
            # On the already-empty document a delete key is a NO-OP: it
            # adds no undo entry, so it must not invalidate the group.
            and self._active_seg is not None
            and self._active_seg.document().characterCount() > 1
        )
        pasting = (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
            and event.key() == Qt.Key.Key_V
        )
        if editing or pasting:
            self._group_undo_pending = False
            self._group_redo_pending = False
            self._group = None

    def _flow_edit_check(self, event):
        """wordflow: a plain edit pushed above the flow inserts makes the
        paired walk mismatched -- drop the ledger (the same rule the
        group machinery uses; those entries then undo unpaired, the
        recorded limit)."""
        if not self._flow_pairs:
            return
        text = event.text()
        editing = bool(text and text != "\b") or event.key() in (
            Qt.Key.Key_Backspace,
            Qt.Key.Key_Delete,
        )
        pasting = (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
            and event.key() == Qt.Key.Key_V
        )
        if editing or pasting:
            self._flow_pairs = []
            self._flow_undone = False

    def _flow_revert(self):
        """wordflow paired undo: the flow's (target insert, donor removal)
        pairs walk LIFO -- Qt's own undo re-lands every block at the
        donor's head, in order, with no hand-made capture -- then the
        user's delete undoes: one Ctrl+Z, document baseline."""
        for t, d in reversed(self._flow_pairs):
            t.document().undo()
            d.document().undo()
        self._flow_undone = True
        target = self._flow_pairs[0][0]
        cursor = target.textCursor()
        target.document().undo(cursor)
        target.setTextCursor(cursor)
        self._apply_scene_rect()
        self.canvas.update()
        self._position_active()
        self.ensureCursorVisible()

    def _flow_reapply(self):
        """wordflow redo side: the delete redoes first, then the pairs
        walk FIFO (donor redo + target redo) -- skipping either half
        would duplicate the transferred blocks."""
        target = self._flow_pairs[0][0]
        cursor = target.textCursor()
        target.document().redo(cursor)
        target.setTextCursor(cursor)
        for t, d in self._flow_pairs:
            d.document().redo()
            t.document().redo()
        self._flow_undone = False
        self._apply_scene_rect()
        self.canvas.update()
        self._position_active()
        self.ensureCursorVisible()

    def _clear_foreign_selections(self):
        for s in self.store.segments:
            if s is self._active_seg:
                continue
            c = s.textCursor()
            if c.hasSelection():
                c.clearSelection()
                s.setTextCursor(c)
        self.canvas.update()

    def _boundary_nav(self, event):
        """Cross-segment navigation: fires ONLY where the golden
        editor would no-op (caret pinned at a segment edge or on its
        first/last page). Every other key passes through untouched --
        golden editing behavior stays intact."""
        seg = self._active_seg
        if seg is None or seg.isReadOnly():
            return False
        key = event.key()
        mods = event.modifiers()

        # Global jumps: Ctrl+Home / Ctrl+End always cross segments.
        if mods & Qt.KeyboardModifier.ControlModifier:
            if key == Qt.Key.Key_Home:
                self._enter_segment(0, at_start=True)
                return True
            if key == Qt.Key.Key_End:
                self._enter_segment(len(self.store.segments) - 1, at_start=False)
                return True
            return False

        cursor = seg.textCursor()
        idx = self.store.segments.index(seg)
        if key in self._NAV_FORWARD and cursor.atEnd():
            if idx + 1 < len(self.store.segments):
                self._enter_segment(idx + 1, at_start=True)
                return True
            return False
        if key in self._NAV_BACKWARD and cursor.atStart():
            if idx > 0:
                self._enter_segment(idx - 1, at_start=False)
                return True
            return False

        # PageDown on the segment's LAST page (caret not atEnd yet,
        doc_y = seg.cursorRect().y() + seg.verticalScrollBar().value()
        breaks = seg._page_breaks
        if (
            key == Qt.Key.Key_PageDown
            and len(breaks) >= 2
            and doc_y >= breaks[-2]
            and idx + 1 < len(self.store.segments)
        ):
            self._enter_segment(idx + 1, at_start=True)
            return True
        if (
            key == Qt.Key.Key_PageUp
            and len(breaks) >= 2
            and doc_y < breaks[1]
            and idx > 0
        ):
            self._enter_segment(idx - 1, at_start=False)
            return True
        return False

    def _enter_segment(self, index, at_start):
        """Activates a segment by index and pins the caret at its
        start (forward travel) or end (backward travel), scrolling
        the global view to the caret's page."""
        seg = self.store.segments[index]
        base = self.store.first_page_of(seg)
        page = base if at_start else base + seg.get_page_count() - 1
        self.activate_page(page)
        cursor = seg.textCursor()
        if at_start:
            cursor.setPosition(0)
        else:
            cursor.movePosition(pdv.QTextCursor.MoveOperation.End)
        seg.setTextCursor(cursor)
        self.scroll_to_page(page)
        seg.setFocus()

    def _watch_drain(self):
        """trigger for golden-editor deletes: snapshot every
        segment's block count BEFORE the key lands; a zero-timeout
        check runs AFTER the delete. Any segment that was big and is
        now tiny was drained -> refill queue."""
        from PySide6.QtCore import QTimer

        self._drain_snapshot = [
            (s, s.document().blockCount()) for s in self.store.segments
        ]
        QTimer.singleShot(0, self._check_drained)

    def _check_drained(self):
        snap = getattr(self, "_drain_snapshot", None)
        if snap is None:
            return
        self._drain_snapshot = None
        drained = [
            seg
            for seg, pre in snap
            if seg in self.store.segments
            and pre >= 2000
            and seg.document().blockCount() < 1000
        ]
        if drained:
            self._schedule_refill(drained)

    def _schedule_refill(self, need=None):
        """drained segments pull blocks from a donor neighbor. A
        segment is DRAINED only if it WAS big and is NOW tiny -- the
        natural 1-block tail of a fresh document fails that test and
        must never trigger (v1 bug: it cascaded, shuffling every
        segment after load and corrupting group restores). Donor is
        never the ACTIVE segment."""
        if need is None:
            need = [
                s
                for s in self.store.segments
                if s.document().blockCount() < 1000
                and getattr(s, "_scan_block_count", 0) >= 2000
            ]
        if not need:
            return
        if self._flow_state is None:
            self._flow_state = {"queue": list(need)}
            # wordflow: a new flow owns the ledger - older pairs (already
            self._flow_pairs = []
            self._flow_undone = False
            if self._flow_timer is None:
                from PySide6.QtCore import QTimer

                self._flow_timer = QTimer(self)
                self._flow_timer.setInterval(0)
                self._flow_timer.timeout.connect(self._flow_slice)
            if not self._flow_timer.isActive():
                self._flow_timer.start()

    def _flow_slice(self):
        """One refill step: move up to 2,000 blocks from the donor's
        HEAD into the drained target (fragment move -- the fluid
        build's proven pattern: select [0, next_block.position()),
        which keeps every paragraph separator intact). Scans republish
        both segments; the loop runs until the target reaches
        ~SEGMENT_BLOCKS or no eligible donor remains."""
        state = self._flow_state
        if state is None:
            if self._flow_timer is not None:
                self._flow_timer.stop()
            return
        segs = self.store.segments
        state["queue"] = [s for s in state["queue"] if s in segs]
        if not state["queue"]:
            self._flow_timer.stop()
            self._flow_state = None
            return
        target = state["queue"][0]
        if target.document().blockCount() >= 23000:
            state["queue"].pop(0)
            return
        idx = segs.index(target)
        donor = None
        if idx + 1 < len(segs) and segs[idx + 1] is not self._active_seg:
            donor = segs[idx + 1]
        if donor is None:
            # only neighbor is the ACTIVE segment: content must never
            # flow DOWN from under the caret - skip this target
            state["queue"].pop(0)
            return

        # a cold donor must be warmed BEFORE the move is measured
        if self.store.is_cold(donor):
            self.store.warm(donor)
        move = min(2000, donor.document().blockCount() - 1)
        if move <= 0:
            state["queue"].pop(0)
            return
        # wordflow: record the pair only when the target's own stack can
        paired = target.document().isUndoRedoEnabled()
        if paired:
            donor.document().setUndoRedoEnabled(True)
        donor_doc = donor.document()
        after = donor_doc.findBlockByNumber(move)
        if after.isValid():
            stop = after.position()
        else:
            stop = donor_doc.characterCount() - 1
        src = pdv.QTextCursor(donor_doc)
        src.setPosition(0)
        src.setPosition(stop, pdv.QTextCursor.MoveMode.KeepAnchor)
        frag = src.selection()
        t_cursor = pdv.QTextCursor(target.document())
        t_cursor.movePosition(pdv.QTextCursor.MoveOperation.End)
        t_cursor.insertFragment(frag)
        src.removeSelectedText()
        if paired and donor.document().blockCount() > 1:
            self._flow_pairs.append((target, donor))
        if donor.document().blockCount() <= 1:
            donor.setReadOnly(True)
            if donor in self.store.segments:
                self.store.segments.remove(donor)
            proxy = self._proxies.pop(donor, None)
            if proxy is not None:
                proxy.hide()
            # a deleteLater'd donor cannot answer the paired undo: its
            self._flow_pairs = [
                (t, d) for (t, d) in self._flow_pairs if d is not donor
            ]
            donor.deleteLater()
        self._apply_scene_rect()
        self.canvas.update()
