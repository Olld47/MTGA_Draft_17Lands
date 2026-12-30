"""
src/log_scanner.py

This module contains the ArenaScanner class used for parsing the Arena log
and managing the state of the current draft (packs, picks, event info).
"""

import os
import json
import re
import logging
import threading
import time
from enum import Enum
from typing import List, Optional

import src.constants as constants
from src.card_data import CardData
from src.card_logic import format_filter_label
from src.draft_session import DraftSession, LogOffset
from src.logger import create_logger
from src.set_metrics import SetMetrics
from src.dataset import Dataset
from src.dataset_selector import DatasetSelector
from src.tier_list import TierList
from src.scanner_state import (
    ScannerPhase,
    ScannerEvent,
    TRANSITIONS,
    FAMILY_SCANS,
    derive_scanner_phase,
)
from src.utils import (
    process_json,
    json_find,
    detect_string,
    normalize_color_string,
)

if not os.path.exists(constants.DRAFT_LOG_FOLDER):
    os.makedirs(constants.DRAFT_LOG_FOLDER)

LOG_TYPE_DRAFT = "draftLog"

# Account inventory that Arena attaches to draft messages. The scanner never reads it.
INVENTORY_KEYS = ("DTO_InventoryInfo", "InventoryInfo")

logger = create_logger()

_dataset_selector = DatasetSelector()


READ_CHUNK_SIZE = 64 * 1024
_LINE_BREAKS = re.compile(rb"\r\n|\n|\r")


def read_log_lines(path: str, offset: int):
    """Yield each complete line after a byte offset, with the offset that follows it.

    Reads bounded chunks instead of line-delimited iteration or tell(), so a
    large CR-only Arena log neither spikes memory nor pays text-mode tell()
    overhead on startup. Supports LF, CRLF and bare-CR records; a trailing CR
    that could be half a CRLF write is left for the next scan unless the
    preceding record was bare CR.
    """
    with open(path, "rb") as log:
        log.seek(offset)
        # A trailing CR could be half a CRLF write. Accept it only if the
        # preceding record used bare CR, including when resuming a replay.
        previous_cr = False
        if offset:
            log.seek(offset - 1)
            previous_cr = log.read(1) == b"\r"
            log.seek(offset)
        pending = b""
        while True:
            chunk = log.read(READ_CHUNK_SIZE)
            if not chunk:
                # At EOF no later LF can arrive to complete a CRLF, so a
                # trailing CR is a complete bare-CR separator.
                if pending.endswith(b"\r"):
                    line = pending[:-1].decode("utf-8", errors="replace")
                    yield line + "\n", offset + len(pending)
                return
            data = pending + chunk
            pos = 0
            last = 0
            for match in _LINE_BREAKS.finditer(data):
                end = match.end()
                # A trailing CR at the chunk boundary may be half of a CRLF.
                if end == len(data) and data[match.start():end] == b"\r":
                    break
                record = data[last:match.start()]
                separator = data[match.start():end]
                previous_cr = separator == b"\r"
                offset += end - last
                last = end
                pos = end
                yield record.decode("utf-8", errors="replace") + "\n", offset
            pending = data[last:]


def strip_inventory(line: str) -> str:
    """Remove the account inventory from a log line, leaving other lines unchanged."""
    if not any(f'"{key}"' in line for key in INVENTORY_KEYS):
        return line

    json_start = line.find("{")
    if json_start == -1:
        return line

    try:
        data = json.loads(line[json_start:])
    except json.JSONDecodeError as error:
        logger.warning("Draft log line kept its inventory, invalid JSON: %s", error)
        return line

    for key in INVENTORY_KEYS:
        data.pop(key, None)

    # Compact like Arena's own output: the scanner searches for '"CardPool":['
    return line[:json_start] + json.dumps(data, separators=(",", ":"))


class Source(Enum):
    REFRESH = 1
    UPDATE = 2


class ArenaScanner:
    """Class that handles the processing of the information within Arena Player.log file"""

    def __init__(
        self,
        filename,
        set_list,
        sets_location: str = constants.SETS_FOLDER,
        step_through: bool = False,
        retrieve_unknown: bool = False,
        db_path: str = None,
        state_file: Optional[str] = None,
    ):
        self.arena_file = filename
        self.set_list = set_list
        self.draft_log = logging.getLogger(LOG_TYPE_DRAFT)
        self.draft_log.setLevel(logging.INFO)
        self.sets_location = sets_location
        # Injectable persistence path (Ticket 08): tests pass a tmp_path-backed
        # file; production keeps the TEMP_FOLDER default, resolved at
        # construction time so monkeypatched paths still apply.
        state_path = (
            state_file
            if state_file is not None
            else os.path.join(constants.TEMP_FOLDER, "active_draft_state.json")
        )

        # CENTRAL DATA LOCK: Co-ordinates UI and Background Threading
        self.lock = threading.RLock()

        self.logging_enabled = False
        self.step_through = step_through
        self.set_data = Dataset(retrieve_unknown, db_path)
        self.tier_list = TierList()

        # authority for identity, pack/pick, pools/history and log cursors.
        # Scanner behavior accesses this state explicitly through session; it
        # owns only runtime state, log scanning, event dispatch, Dataset
        # coordination, and phase maintenance.
        self.session = DraftSession(state_path)

        self.data_source = "None"
        self._last_seen_timestamp = "Unknown"
        self.session.load()
        self._phase = derive_scanner_phase(
            draft_type=self.session.draft_type,
            draft_label=self.session.draft_label,
            draft_sets=self.session.draft_sets,
            taken_cards=self.session.taken_cards,
            current_pick=self.session.current_pick,
            current_picked_pick=self.session.current_picked_pick,
        )

    @property
    def phase(self) -> ScannerPhase:
        """Current ScannerPhase — the explicit state machine view (issue 11).

        The phase is driven by the dispatch's TRANSITIONS lookup, not by
        field inspection: scanner fields stay the source of truth for
        behavior, and this property is what the state-walkthrough tests pin.
        """
        return self._phase


    def set_arena_file(self, filename):
        """Updates the log path and resets pointers for a clean scan."""
        with self.lock:
            if self.arena_file != filename:
                logger.info(f"Scanner path updated to: {filename}")
                self.arena_file = filename
                self.session.search_offset = 0
                self.session.draft_start_offset = 0
                self.session.file_size = 0
                self.clear_draft(True)

                # Do not write to past draft logs
                if os.path.basename(filename).startswith("DraftLog_"):
                    self.log_enable(False)

    def log_enable(self, enable):
        """Enable/disable the application draft log feature"""
        with self.lock:
            self.logging_enabled = enable
            self.log_suspend(not enable)

    def log_suspend(self, suspended):
        """Prevents the application from updating the draft log file"""
        with self.lock:
            if suspended:
                self.draft_log.setLevel(logging.CRITICAL)
            elif self.logging_enabled:
                self.draft_log.setLevel(logging.INFO)

    def __new_log(self, card_set, event, draft_id):
        """Create a new draft log file"""
        if not self.logging_enabled:
            return

        try:
            log_name = f"DraftLog_{card_set}_{event}_{draft_id}.log"
            log_path = os.path.join(constants.DRAFT_LOG_FOLDER, log_name)

            # Prevent writing to the file we are currently reading
            if os.path.abspath(self.arena_file) == os.path.abspath(log_path):
                return

            for handler in self.draft_log.handlers:
                if isinstance(handler, logging.FileHandler):
                    self.draft_log.removeHandler(handler)
                    handler.close()
            formatter = logging.Formatter(
                "%(asctime)s,%(message)s", datefmt="<%d%m%Y %H:%M:%S>"
            )
            new_handler = logging.FileHandler(log_path, delay=True)
            new_handler.setFormatter(formatter)
            self.draft_log.addHandler(new_handler)
            logger.info("Creating new draft log: %s", log_path)
        except Exception as error:
            logger.error(error)


    def clear_draft(self, full_clear):
        with self.lock:
            if full_clear:
                self.set_data.clear()
            self.session.clear(full_clear)
            self.data_source = "None"
            self._phase = derive_scanner_phase(
                draft_type=self.session.draft_type,
                draft_label=self.session.draft_label,
                draft_sets=self.session.draft_sets,
                taken_cards=self.session.taken_cards,
                current_pick=self.session.current_pick,
                current_picked_pick=self.session.current_picked_pick,
            )

    def _mark_draft_complete(self):
        """Retires the live pack/pick when a draft's terminal DeckSelect is seen.

        Unlike clear_draft, the drafted pool (taken_cards) and draft history are
        kept so the recap of the finished draft still works; only the live
        "currently drafting" state is retired. The draft_type is reset to
        UNKNOWN so the next EventJoin is treated as a fresh draft.

        The event identity (event_string/draft_label/draft_sets) is preserved —
        the recap gate (compute_draft_complete) keys off draft_label, so wiping
        it here would permanently block the recap. A later EventJoin with a new
        transaction id still wipes and re-registers via __check_event.
        """
        with self.lock:
            was_active = self.session.draft_type != constants.LIMITED_TYPE_UNKNOWN
            self.session.complete()
            self._phase = derive_scanner_phase(
                draft_type=self.session.draft_type,
                draft_label=self.session.draft_label,
                draft_sets=self.session.draft_sets,
                taken_cards=self.session.taken_cards,
                current_pick=self.session.current_pick,
                current_picked_pick=self.session.current_picked_pick,
            )
        if was_active:
            logger.info("Draft completed; cleared active state")

    def _write_draft_log(self, line):
        """Record a log line in the draft log, without the account inventory."""
        if self.draft_log.isEnabledFor(logging.INFO):
            self.draft_log.info("%s", strip_inventory(line.strip()))

    def draft_start_search(self):
        """Search for the string that represents the start of a draft"""

        with self.lock:
            try:
                arena_file_size = os.path.getsize(self.arena_file)
                if self.session.file_size > arena_file_size:
                    self.clear_draft(True)
                    logger.info(
                        "New Arena Log Detected (%d), (%d)",
                        self.session.file_size,
                        arena_file_size,
                    )
                self.session.file_size = arena_file_size
                offset = self.session.search_offset
            except Exception:
                return False

        update = False
        event_type = ""
        event_line = ""
        draft_id = ""

        try:
            for line, offset in read_log_lines(self.arena_file, offset):
                    with self.lock:
                        self.session.search_offset = offset

                    if line.startswith("[UnityCrossThreadLogger]"):
                        content = line[24:].strip()
                        if content and content[0].isdigit() and (":" in content):
                            with self.lock:
                                self._last_seen_timestamp = content

                    start_offset = detect_string(line, constants.DRAFT_START_STRINGS)

                    if start_offset != -1:
                        entry_string = line[start_offset:]
                        event_data = process_json(entry_string)
                        is_new, et, did = self.__check_event(event_data)
                        if is_new:
                            update = True
                            event_type = et
                            draft_id = did
                            event_line = line
                            with self.lock:
                                self.session.draft_start_offset = offset
                                self.session.draft_start_time = self._last_seen_timestamp

                    elif "InternalEventName" in line and "CardPool" in line:
                        try:
                            json_start = line.find("{")
                            if json_start != -1:
                                event_data = process_json(line[json_start:])
                                internal_name = json_find(
                                    "InternalEventName", event_data
                                )
                                if internal_name:
                                    dummy_payload = {"EventName": internal_name}
                                    is_new, et, did = self.__check_event(dummy_payload)
                                    if is_new:
                                        update = True
                                        event_type = et
                                        draft_id = did
                                        event_line = line
                                        card_pool = json_find("CardPool", event_data)
                                        with self.lock:
                                            self.session.draft_start_offset = offset
                                            if card_pool:
                                                self.session.taken_cards = [
                                                    str(c) for c in card_pool
                                                ]
                        except Exception as e:
                            logger.error(f"Error parsing Deck Recovery line: {e}")

            if update:
                with self.lock:
                    if self.session.draft_sets:
                        self.__new_log(self.session.draft_sets[0], event_type, draft_id)
                    self._write_draft_log(event_line)
                    self.session.pick_offset.position = self.session.draft_start_offset
                    self.session.pack_offset.position = self.session.draft_start_offset
                    self.session.pool_offset.position = self.session.draft_start_offset
        except Exception as error:
            logger.error(error)

        return update

    def __check_event(self, event_data):
        """Parse a draft start string and extract pertinent information"""
        update = False
        event_type = ""
        draft_id = ""
        try:
            raw_id = json_find("id", event_data)
            draft_id = str(raw_id) if raw_id is not None else ""
            event_name = json_find("EventName", event_data)

            with self.lock:
                current_event_string = self.session.event_string
                current_transaction_id = str(
                    self.session.current_transaction_id
                )

            if current_event_string == event_name:
                if current_transaction_id == draft_id:
                    return update, event_type, draft_id
                if json_find("EntryCurrencyType", event_data) is None:
                    return update, event_type, draft_id

            logger.info("Event found %s", event_name)
            event_match, event_type, event_label, event_set, number_of_players = (
                self.__check_special_event(event_name)
            )
            if not event_match:
                event_match, event_type, event_label, event_set, number_of_players = (
                    self.__check_standard_event(event_name)
                )

            if event_match:
                self.clear_draft(False)
                with self.lock:
                    self.session.draft_type = constants.LIMITED_TYPES_DICT[event_type]
                    self.session.draft_sets = event_set
                    self.session.draft_label = event_label
                    self.session.event_string = event_name
                    self.session.current_transaction_id = draft_id
                    self.session.number_of_players = number_of_players
                    self._phase = derive_scanner_phase(
                        draft_type=self.session.draft_type,
                        draft_label=self.session.draft_label,
                        draft_sets=self.session.draft_sets,
                        taken_cards=self.session.taken_cards,
                        current_pick=self.session.current_pick,
                        current_picked_pick=self.session.current_picked_pick,
                    )
                    self.session.save()
                update = True

        except Exception as error:
            logger.error(error)

        return update, event_type, draft_id

    def __check_special_event(self, event_name):
        # A specific Qualifier + Draft rule must win over generic Qualifier.
        for event in sorted(
            self.set_list.special_events,
            key=lambda event: len(event.keywords),
            reverse=True,
        ):
            if event.type in constants.LIMITED_TYPES_DICT and all(
                x in event_name for x in event.keywords
            ):
                number_of_players = (
                    4
                    if constants.PICK_TWO_EVENT_STRING in event_name
                    else event.number_of_players
                )
                return (
                    True,
                    event.type,
                    event.label[:12],
                    [event.set_code],
                    number_of_players,
                )
        return False, "", "", "", 8

    def __check_standard_event(self, event_name):
        event_match = False
        event_type = ""
        event_label = ""
        event_set = []
        number_of_players = 8
        # Arena logs call Dominaria "DAR" while the datasets use "DOM".
        event_sections = [
            constants.ARENA_SET_ALIASES.get(section.upper(), section)
            for section in event_name.split("_")
        ]

        # Prefer the complete format over an embedded shorter name:
        # PickTwoTradDraft/TradDraft, PickTwoQuickDraft/QuickDraft and
        # TradSealed/Sealed use different rules and statistics.
        events = [
            i
            for i in sorted(constants.LIMITED_TYPES_DICT, key=len, reverse=True)
            for x in event_sections
            if i in x
        ]
        if not events and "Bot" in event_sections and "Draft" in event_sections:
            events.append(constants.LIMITED_TYPE_STRING_DRAFT_QUICK)

        if not events and [
            i
            for i in constants.DRAFT_DETECTION_CATCH_ALL
            for x in event_sections
            if i in x
        ]:
            events.append(constants.LIMITED_TYPE_STRING_DRAFT_PREMIER)

        if events:
            upper_sections = [sec.upper() for sec in event_sections]
            for i in sorted(
                self.set_list.data.values(), key=lambda v: len(v.set_code), reverse=True
            ):
                if not i.set_code:
                    continue
                normalized_code = i.set_code.replace("-", " ").replace("CUBE", " CUBE ")
                code_parts = normalized_code.split()
                if all(
                    any(part.upper() in sec for sec in upper_sections)
                    for part in code_parts
                ):
                    event_set = [i.set_code]
                    break

            if not event_set:
                for section in event_sections:
                    if any(ev in section for ev in events) or section.isdigit():
                        continue
                    if section.upper() in ["TRAD", "COMP", "BOT", "PICK", "TWO"]:
                        continue
                    if 3 <= len(section) <= 4 and section.isalnum():
                        event_set = [section.upper()]
                        break

            event_set = ["UNKN"] if not event_set else event_set

            if events[0] == constants.LIMITED_TYPE_STRING_SEALED:
                event_type = (
                    constants.LIMITED_TYPE_STRING_TRAD_SEALED
                    if "Trad" in event_sections
                    else constants.LIMITED_TYPE_STRING_SEALED
                )
            else:
                event_type = events[0]

            event_label = event_type
            event_match = True
            number_of_players = (
                4 if constants.PICK_TWO_EVENT_STRING in event_name else 8
            )

        return event_match, event_type, event_label, event_set, number_of_players

    # =========================================================================
    # CORE MODULAR LOGIC ENGINES
    # =========================================================================

    def _scan_log_for_events(self, cursor: LogOffset, search_strings: list):
        """A robust generator that handles all file IO and yielding of JSON payloads. Completely lock-free during IO.

        Reads from cursor.position and advances it past every consumed line, so a
        re-scan resumes where the last pass stopped. Each call site owns its own
        cursor (pack/pick/pool) and passes it by reference.
        """
        offset = cursor.position

        try:
            # Binary iteration with accumulated byte offsets avoids tell() on a
            # text file, which added seconds to startup on large logs; handles
            # LF, CRLF and bare-CR Arena logs.
            for line, current_pos in read_log_lines(self.arena_file, offset):
                cursor.position = current_pos

                if line.startswith("[UnityCrossThreadLogger]"):
                    content = line[24:].strip()
                    if content and content[0].isdigit() and (":" in content):
                        self._last_seen_timestamp = content

                start_idx = detect_string(line, search_strings)
                if start_idx != -1:
                    self._write_draft_log(line)
                    # Ensure we grab the start of the valid JSON dictionary
                    json_start = line.find("{")
                    if json_start != -1:
                        yield line[json_start:]
                    else:
                        yield line[start_idx:]
        except Exception as e:
            logger.error(f"Error scanning {search_strings}: {e}")

    def _parse_events(
        self, cursor: LogOffset, search_strings: list, extractor_func: callable
    ) -> bool:
        """Generic event processor that DRYs up JSON parsing, looping, and error handling."""
        update = False

        flat_search = []
        for s in search_strings:
            if isinstance(s, list):
                flat_search.extend(s)
            else:
                flat_search.append(s)

        for payload in self._scan_log_for_events(cursor, flat_search):
            try:
                draft_data = process_json(payload)
                if not draft_data:
                    try:
                        draft_data = json.loads(payload)
                    except Exception:
                        pass

                if draft_data and extractor_func(draft_data):
                    update = True

                if self.step_through:
                    break
            except Exception as e:
                logger.error(f"Parse Error for {flat_search}: {e}")
        return update

    def _process_pack_data(
        self,
        pack: int,
        pick: int,
        pack_cards: list,
        draft_id: str = None,
    ):
        """Universal handler for processing pack permutations across all Draft formats."""
        if not pack or not pick or not pack_cards:
            return False

        with self.lock:
            self._check_and_wipe_stale_pool(
                pack, pick, pack_cards, draft_id, is_pack=True
            )

            expected_players = (
                4
                if self.session.draft_type
                in [
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK,
                ]
                else 8
            )
            self.session.number_of_players = expected_players

            # Handle Pack Transitions securely
            if (
                pack > self.session.previous_scanned_pack
                or len(self.session.initial_pack) != expected_players
            ):
                self.session.initial_pack = [[] for _ in range(expected_players)]
                self.session.pack_cards = [[] for _ in range(expected_players)]
                self.session.previous_scanned_pack = pack
            elif pack < self.session.previous_scanned_pack:
                # Ignore severely delayed logs from a completely different pack to prevent memory corruption
                return False

            pack_index = (pick - 1) % expected_players

            # Prevent duplicate processing of the exact same pack
            if (
                len(self.session.pack_cards) > pack_index
                and self.session.pack_cards[pack_index] == pack_cards
            ):
                return False

            # Commit Data safely
            if len(self.session.initial_pack[pack_index]) == 0 and pick <= expected_players:
                self.session.initial_pack[pack_index] = pack_cards

            self.session.pack_cards[pack_index] = pack_cards

            # Update High Watermark
            is_new_high_watermark = False
            if pack > self.session.current_pack or (
                pack == self.session.current_pack and pick >= self.session.current_pick
            ):
                self.session.current_pack, self.session.current_pick = pack, pick
                is_new_high_watermark = True

            # Record History
            self._record_pack(pack, pick, pack_cards)
            self.session.save()

        return is_new_high_watermark

    def _process_pick_data(
        self, pack: int, pick: int, cards: list, draft_id: str = None
    ):
        """Universal handler for processing human and bot picks."""
        if not cards or not pack or not pick:
            return False

        with self.lock:
            self._check_and_wipe_stale_pool(pack, pick, cards, draft_id)

            # DYNAMIC EVENT UPGRADE: If MTGA mislabels a Pick-Two draft as a standard draft,
            # detect it based on the number of cards in the first pick payload.
            if len(cards) >= 2 and self.session.draft_type not in [
                constants.LIMITED_TYPE_DRAFT_PICK_TWO,
                constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD,
                constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK,
            ]:
                logger.info(
                    f"Dynamically upgrading event to Pick-Two based on payload size: {len(cards)}"
                )
                if self.session.draft_type == constants.LIMITED_TYPE_DRAFT_TRADITIONAL:
                    self.session.draft_type = constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD
                elif self.session.draft_type == constants.LIMITED_TYPE_DRAFT_QUICK:
                    self.session.draft_type = constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK
                else:
                    self.session.draft_type = constants.LIMITED_TYPE_DRAFT_PICK_TWO
                # Keep packs recorded under 8 seats; picks 1-4 use the same slot in a
                # 4-seat pod. A seat-count mismatch would otherwise discard them.
                self.session.initial_pack = self.session.initial_pack[:4]
                self.session.pack_cards = self.session.pack_cards[:4]
                self.session.picked_cards = self.session.picked_cards[:4]

            # Enforce maximum cards per pick to prevent MTGA JSON array-bloat bugs
            cards = cards[: self.cards_per_pick]

            expected_players = (
                4
                if self.session.draft_type
                in [
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK,
                ]
                else 8
            )
            self.session.number_of_players = expected_players

            # Prevent duplicate processing of historical picks when reconstructing state
            if pack < self.session.previous_picked_pack:
                return False
            if pack == self.session.previous_picked_pack and pick <= self.session.current_picked_pick:
                return False

            pack_index = (pick - 1) % expected_players

            if (
                pack > self.session.previous_picked_pack
                or len(self.session.picked_cards) != expected_players
            ):
                self.session.picked_cards = [[] for _ in range(expected_players)]

            self.session.picked_cards[pack_index].extend(cards)
            self.session.taken_cards.extend(cards)

            self.session.previous_picked_pack = pack
            self.session.current_picked_pick = pick

            if pack > self.session.current_pack or (
                pack == self.session.current_pack and pick >= self.session.current_pick
            ):
                self.session.current_pack, self.session.current_pick = pack, pick

            self.session.save()
        return True

    def _check_and_wipe_stale_pool(
        self, pack, pick, current_cards, draft_id=None, is_pack=False
    ):
        wipe = False
        str_draft_id = str(draft_id) if draft_id else ""
        str_current_id = str(self.session.current_draft_id) if self.session.current_draft_id else ""

        # 1. Draft ID Exact Match Protection
        if str_draft_id and str_current_id:
            if str_draft_id != str_current_id:
                wipe = True
            else:
                return  # Exact match! We are definitely re-reading history. Do not wipe!
        elif str_draft_id and not str_current_id:
            if not self.session.load(str_draft_id) and self.session.taken_cards:
                wipe = True

        # ID-less bot drafts still need reset detection. A replayed pick can
        # contain a subset of its recorded pack; one shared card is not enough
        # to identify an entire new pack as historical.
        position = (self.session.current_pack, self.session.current_pick)
        if is_pack:
            # Picks are scanned before packs. Their newer watermark must not
            # make earlier, not-yet-reconstructed packs look like a new draft.
            position = max(
                [(self.session.previous_scanned_pack, 0)]
                + [
                    (entry["Pack"], entry["Pick"])
                    for entry in self.session.draft_history
                ]
            )
        backwards = (pack, pick) < position
        if not wipe and backwards and current_cards:
            is_historical = any(
                entry["Pack"] == pack
                and entry["Pick"] == pick
                and all(c in entry["Cards"] for c in current_cards)
                for entry in self.session.draft_history
            )
            wipe = not is_historical

        if wipe:
            logger.info(
                f"Stale Pool Wiped. Trigger: Pack {pack} Pick {pick} vs Current P{self.session.current_pack}P{self.session.current_pick}"
            )
            self.session.taken_cards = []
            self.session.picked_cards = [[] for _ in range(self.session.number_of_players)]
            self.session.draft_history = []
            self.session.sideboard = []
            self.session.current_pack = 0
            self.session.current_pick = 0
            self.session.previous_picked_pack = 0
            self.session.previous_scanned_pack = 0
            self.session.current_picked_pick = 0
            self.session.initial_pack = [[] for _ in range(self.session.number_of_players)]
            self.session.pack_cards = [[] for _ in range(self.session.number_of_players)]

        if str_draft_id and str_draft_id != str_current_id:
            self.session.current_draft_id = str_draft_id
            self.session.save()

    # =========================================================================
    # EVENT DISPATCHER
    # =========================================================================

    def draft_data_search(self):
        update = False
        changes = self.__perform_search_logic()

        is_unknown = False
        with self.lock:
            is_unknown = self.session.draft_type == constants.LIMITED_TYPE_UNKNOWN

        if is_unknown:
            self.draft_start_search()

        with self.lock:
            if changes:
                update = True

        return update

    def __perform_search_logic(self):
        """Dispatches log scanning safely lock-free."""
        with self.lock:
            pk, pi = self.session.current_pack, self.session.current_pick
            pp = self.session.current_picked_pick

        explicit_update = False
        phase = self._phase

        # RECOVERY MODE: If the app restarts mid-draft and misses EventJoin,
        # infer the draft type from the active log events. The label is set so
        # the recap gate (compute_draft_complete) still recognizes the type when
        # the pool is finished; a later EventJoin overwrites it via __check_event.
        # The short-circuit evaluation order of the old if/elif chain is
        # preserved exactly (a fired pack search skips the pick search, etc.).
        if self.session.draft_type == constants.LIMITED_TYPE_UNKNOWN:
            fired = None
            if self._search_pack_notify():
                fired = ScannerEvent.PACK_NOTIFY
            elif self._search_pick_human():
                fired = ScannerEvent.PICK_HUMAN
            else:
                bot_result = self._search_pack_bot()
                if bot_result == ScannerEvent.PACK_BOT:
                    fired = ScannerEvent.PACK_BOT
                elif self._search_pick_bot():
                    fired = ScannerEvent.PICK_BOT
                elif self._search_card_pool():
                    fired = ScannerEvent.CARD_POOL
                elif bot_result == ScannerEvent.DECK_SELECT_COMPLETED:
                    fired = ScannerEvent.DECK_SELECT_COMPLETED

            if fired in (
                ScannerEvent.PACK_NOTIFY,
                ScannerEvent.PICK_HUMAN,
            ):
                self.session.draft_type = constants.LIMITED_TYPE_DRAFT_PREMIER_V2
                self.session.draft_label = constants.LIMITED_TYPE_STRING_DRAFT_PREMIER
                self.session.number_of_players = 8
                explicit_update = True
            elif fired in (
                ScannerEvent.PACK_BOT,
                ScannerEvent.PICK_BOT,
            ):
                self.session.draft_type = constants.LIMITED_TYPE_DRAFT_QUICK
                self.session.draft_label = constants.LIMITED_TYPE_STRING_DRAFT_QUICK
                self.session.number_of_players = 8
                explicit_update = True
            elif fired == ScannerEvent.CARD_POOL:
                self.session.draft_type = constants.LIMITED_TYPE_SEALED
                self.session.draft_label = constants.LIMITED_TYPE_STRING_SEALED
                explicit_update = True

            if fired is not None:
                phase = self._apply_transition(phase, fired)
        else:
            # Typed draft/sealed: scan the protocol family's events in the
            # registered order (FAMILY_SCANS preserves the pre-refactor order
            # verbatim) and advance the machine via the TRANSITIONS table.
            for event, handler_name in FAMILY_SCANS[self.session.draft_type]:
                fired = getattr(self, handler_name)()
                if not fired:
                    continue
                fired_event = (
                    fired if isinstance(fired, ScannerEvent) else event
                )
                phase = self._apply_transition(phase, fired_event)
                explicit_update = True

        self._phase = phase

        with self.lock:
            return bool(
                (pk != self.session.current_pack)
                or (pi != self.session.current_pick)
                or (pp != self.session.current_picked_pick)
                or explicit_update
            )

    def _apply_transition(self, phase, fired):
        """Look up (phase, fired event) in TRANSITIONS and return the target
        phase. An unregistered combination fails loud — the event is still
        processed by its handler (behavior is preserved), but the machine must
        not pretend a transition happened."""
        transition = TRANSITIONS.get((phase, fired))
        if transition is None:
            logger.warning(
                "No registered transition: phase %s + event %s "
                "(processing anyway)",
                phase.value,
                fired.value,
            )
            return phase
        return transition.target

    # =========================================================================
    # MODULAR PARSERS
    # =========================================================================

    def _search_pack_notify(self) -> bool:
        def _extract(data):
            cards_raw = json_find("PackCards", data)
            if not cards_raw:
                return False

            p_val = json_find("SelfPack", data)
            pi_val = json_find("SelfPick", data)
            pack = int(p_val) if p_val is not None else 0
            pick = int(pi_val) if pi_val is not None else 0

            draft_id = json_find("DraftId", data)
            if draft_id is None:
                draft_id = json_find("draftId", data)

            pack_cards = (
                [str(c) for c in cards_raw]
                if isinstance(cards_raw, list)
                else str(cards_raw).split(",")
            )

            return self._process_pack_data(
                pack=pack,
                pick=pick,
                pack_cards=pack_cards,
                draft_id=str(draft_id) if draft_id else "",
            )

        return self._parse_events(
            self.session.pack_offset, [constants.DRAFT_PACK_STRING_PREMIER], _extract
        )

    def _search_pick_human(self) -> bool:
        def _extract(data):
            grp_ids = json_find("GrpIds", data)
            if grp_ids is None:
                grp_ids = json_find("cardIds", data)

            if grp_ids is not None and isinstance(grp_ids, list):
                cards = [str(x) for x in grp_ids if str(x) != "0"]
            else:
                grp_id = json_find("GrpId", data)
                if grp_id is None:
                    grp_id = json_find("cardId", data)
                if grp_id is None:
                    grp_id = json_find("PickGrpId", data)
                cards = (
                    [str(grp_id)] if grp_id is not None and str(grp_id) != "0" else []
                )

            if not cards:
                return False

            p_val = json_find("Pack", data)
            if p_val is None:
                p_val = json_find("packNumber", data)
            pi_val = json_find("Pick", data)
            if pi_val is None:
                pi_val = json_find("pickNumber", data)

            pack = int(p_val) if p_val is not None else 0
            pick = int(pi_val) if pi_val is not None else 0

            draft_id = json_find("DraftId", data)
            if draft_id is None:
                draft_id = json_find("draftId", data)

            return self._process_pick_data(
                pack=pack,
                pick=pick,
                cards=cards,
                draft_id=str(draft_id) if draft_id else "",
            )

        return self._parse_events(
            self.session.pick_offset, [constants.DRAFT_PICK_STRING_PREMIER], _extract
        )

    def _search_pick_v1(self) -> bool:
        def _extract(data):
            p_val = json_find("Pack", data)
            pi_val = json_find("Pick", data)
            pack = int(p_val) if p_val is not None else 0
            pick = int(pi_val) if pi_val is not None else 0

            grp_id = json_find("GrpId", data)
            cards = [str(grp_id)] if grp_id is not None and str(grp_id) != "0" else []
            if not cards:
                return False

            draft_id = json_find("DraftId", data)
            if draft_id is None:
                draft_id = json_find("draftId", data)

            return self._process_pick_data(
                pack=pack,
                pick=pick,
                cards=cards,
                draft_id=str(draft_id) if draft_id else "",
            )

        return self._parse_events(
            self.session.pick_offset, [constants.DRAFT_PICK_STRING_PREMIER_OLD], _extract
        )

    def _search_pack_bot(self):
        """Scan BotDraft pack payloads; returns the fired ScannerEvent
        (PACK_BOT on a live offer, DECK_SELECT_COMPLETED on the terminal
        DeckSelect, None when nothing fired) — the dispatch consumes this
        instead of the old bool-only convention."""
        fired = None

        def _extract(data):
            nonlocal fired
            status = json_find("DraftStatus", data)
            if status != "PickNext":
                # A terminal DeckSelect (DraftStatus "Completed") is the last
                # pack payload of a finished draft. It must not be treated as a
                # live offer, and the finished draft must not be restored as
                # active next boot — otherwise a completed event (whose rotation
                # may have ended) keeps showing stale Pack/Pick data.
                if status and data.get("CurrentModule") == "DeckSelect":
                    fired = ScannerEvent.DECK_SELECT_COMPLETED
                    self._mark_draft_complete()
                return False
            cards = json_find("DraftPack", data)
            if not cards:
                return False

            p_val = json_find("PackNumber", data)
            pi_val = json_find("PickNumber", data)
            # Bot drafts are 0-indexed! So we add 1.
            pack = int(p_val) + 1 if p_val is not None else 1
            pick = int(pi_val) + 1 if pi_val is not None else 1

            pack_cards = (
                [str(c) for c in cards]
                if isinstance(cards, list)
                else str(cards).split(",")
            )
            changed = self._process_pack_data(pack, pick, pack_cards)

            # Quick draft explicit taken cards sync
            picked = json_find("PickedCards", data)
            if picked:
                picked_list = (
                    [str(c) for c in picked]
                    if isinstance(picked, list)
                    else str(picked).split(",")
                )
                if len(picked_list) > len(self.session.taken_cards):
                    self.session.taken_cards = picked_list
                    # Copy: sharing one list makes the next slot-0 pick count twice.
                    self.session.picked_cards[0] = list(picked_list)
                    changed = True
            if changed:
                fired = ScannerEvent.PACK_BOT
            return changed

        self._parse_events(
            self.session.pack_offset, [constants.DRAFT_PACK_STRING_QUICK], _extract
        )
        return fired

    def _search_pick_bot(self) -> bool:
        def _extract(data):
            cids = json_find("CardIds", data)
            if cids is None:
                cids = json_find("cardIds", data)

            if cids is not None and isinstance(cids, list):
                cards = [str(x) for x in cids if str(x) != "0"]
            else:
                cid = json_find("CardId", data)
                if cid is None:
                    cid = json_find("cardId", data)
                cards = [str(cid)] if cid is not None and str(cid) != "0" else []

            if not cards:
                return False

            p_val = json_find("PackNumber", data)
            pi_val = json_find("PickNumber", data)
            pack = int(p_val) + 1 if p_val is not None else 1
            pick = int(pi_val) + 1 if pi_val is not None else 1

            return self._process_pick_data(
                pack=pack,
                pick=pick,
                cards=cards,
            )

        return self._parse_events(
            self.session.pick_offset, [constants.DRAFT_PICK_STRING_QUICK], _extract
        )

    def _search_card_pool(self):
        update = False
        for payload in self._scan_log_for_events(
            self.session.pool_offset, ['"CardPool":[']
        ):
            try:
                data = process_json(payload)
                if not data:
                    continue
                pool = []

                with self.lock:
                    current_event_string = self.session.event_string

                # Check root first
                if "CardPool" in data and "InternalEventName" in data:
                    detected_event_name = data.get("InternalEventName")
                    if (
                        not current_event_string
                        or detected_event_name == current_event_string
                    ):
                        pool.extend(data.get("CardPool", []))
                else:
                    course = data.get("Course", data.get("Courses", {}))
                    if isinstance(course, list):
                        for c in course:
                            name = c.get("InternalEventName")
                            if not current_event_string or name == current_event_string:
                                detected_event_name = name
                                pool.extend(c.get("CardPool", []))
                                break
                    elif isinstance(course, dict):
                        name = course.get("InternalEventName")
                        if not current_event_string or name == current_event_string:
                            detected_event_name = name
                            pool.extend(course.get("CardPool", []))

                # RECOVERY: If we found a pool but didn't have an event registered, register it now
                if pool and not current_event_string and detected_event_name:
                    dummy_payload = {"EventName": detected_event_name}
                    self.__check_event(dummy_payload)

                if pool:
                    pool_strs = [str(x) for x in pool]
                    with self.lock:
                        # A recovered CardPool dump is only the taken pool when
                        # it IS the whole pool (Sealed) or when no event is
                        # registered yet (cold recovery, registered above). For
                        # an actively-tracked draft the dump lists every card
                        # offered across the packs, NOT the cards picked so far
                        # — adopting it would mark a mid-draft reopen as
                        # complete. Keep the accurate taken_cards instead.
                        if not current_event_string or self.session.draft_type in (
                            constants.LIMITED_TYPE_SEALED,
                            constants.LIMITED_TYPE_SEALED_TRADITIONAL,
                        ):
                            if not self.session.taken_cards or sorted(
                                self.session.taken_cards
                            ) != sorted(pool_strs):
                                self.session.taken_cards = pool_strs
                                self.session.save()
                                update = True
            except Exception as e:
                logger.error(f"Card Pool Search Error: {e}")
        return update

    # =========================================================================
    # DATA RETRIEVAL
    # =========================================================================

    def retrieve_data_sources(self):
        """Scan the local Sets folder into a label->path catalog.

        Thin proxy for DatasetSelector.retrieve_data_sources — the catalog
        scan and event-type/group ranking live in src/dataset_selector.py.
        """
        return _dataset_selector.retrieve_data_sources(self.session.draft_type)

    def select_best_dataset(self, s_code: str, event_name: str = "") -> str:
        """Picks the most representative local dataset for an event.

        Ranks every source for the set by event-type agreement with the draft
        (see src.dataset_selector._dataset_event_type_rank) and by user group,
        preferring the broad "All" sample over "Top". Returns the file path,
        or "" when the set has no local dataset. Callers use this instead of
        matching only the set bracket — a set has one dataset per event type,
        and loading the wrong one (e.g. a PickTwo draft for a QuickDraft)
        yields all-zero stats.
        """
        return _dataset_selector.select_best_dataset(
            self.retrieve_data_sources(), s_code, event_name
        )

    def retrieve_set_data(self, file):
        with self.lock:
            self.set_data.clear()
            result = self.set_data.open_file(file)
            self._metrics_cache = SetMetrics(self.set_data)
            return result

    def retrieve_set_metrics(self):
        with self.lock:
            if not hasattr(self, "_metrics_cache") or self._metrics_cache is None:
                self._metrics_cache = SetMetrics(self.set_data)
            return self._metrics_cache

    def retrieve_tier_data(self):
        with self.lock:
            event_set, _ = self.retrieve_current_limited_event()
            data, _ = self.tier_list.retrieve_data(event_set)
            return data

    @staticmethod
    def _has_win_rate(value) -> bool:
        try:
            return float(value) > 0.0
        except (TypeError, ValueError):
            return False

    def retrieve_color_win_rate(self, label_type):
        with self.lock:
            deck_colors = {}
            try:
                ratings = self.set_data.get_color_ratings()
                for filter_key in constants.DECK_FILTERS:
                    std_key = normalize_color_string(filter_key)
                    if std_key not in (
                        constants.FILTER_OPTION_AUTO,
                        constants.FILTER_OPTION_ALL_DECKS,
                    ):
                        # Pairs the dataset lists at 0.0% have no games behind
                        # them; offering them only produces a table of "-".
                        if std_key not in ratings or not self._has_win_rate(
                            ratings[std_key]
                        ):
                            continue
                    deck_colors[filter_key] = format_filter_label(
                        std_key, label_type, ratings
                    )
            except Exception as error:
                logger.error(error)
            return {v: k for k, v in deck_colors.items()}

    def retrieve_current_picked_cards(self) -> List[CardData]:
        with self.lock:
            if self.session.current_pick == 0:
                return []

            expected_players = (
                4
                if self.session.draft_type
                in [
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK,
                ]
                else 8
            )

            pack_index = (self.session.current_pick - 1) % expected_players
            if pack_index < len(self.session.picked_cards):
                return self.set_data.get_data_by_id(self.session.picked_cards[pack_index])
            return []

    def retrieve_current_missing_cards(self) -> List[CardData]:
        with self.lock:
            try:
                expected_players = (
                    4
                    if self.session.draft_type
                    in [
                        constants.LIMITED_TYPE_DRAFT_PICK_TWO,
                        constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD,
                        constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK,
                    ]
                    else 8
                )

                pack_index = (self.session.current_pick - 1) % expected_players
                if pack_index < len(self.session.pack_cards) and pack_index < len(
                    self.session.initial_pack
                ):
                    card_list = [
                        x
                        for x in self.session.initial_pack[pack_index]
                        if x not in self.session.pack_cards[pack_index]
                    ]
                    return self.set_data.get_data_by_id(card_list)
            except Exception as error:
                logger.error(error)
            return []

    def retrieve_current_pack_cards(self) -> List[CardData]:
        with self.lock:
            if self.session.current_pick == 0:
                return []

            expected_players = (
                4
                if self.session.draft_type
                in [
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD,
                    constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK,
                ]
                else 8
            )

            pack_index = (self.session.current_pick - 1) % expected_players
            if pack_index < len(self.session.pack_cards):
                # We return copies of the card dicts so the UI can mutate them (e.g. for display names)
                raw_cards = self.set_data.get_data_by_id(self.session.pack_cards[pack_index])
                pack_cards: List[CardData] = []

                # WHEEL PREDICTION: Cross-reference initial_pack slots to see which cards might come back.
                rotation_size = expected_players

                returnable_picks_by_name = {}
                for i, slot_ids in enumerate(self.session.initial_pack):
                    if i == pack_index or not slot_ids:
                        continue
                    # A pack from slot i wheels back at pick (i+1) + rotation_size
                    return_pick = (i + 1) + rotation_size
                    if return_pick > self.session.current_pick:
                        picked_from_slot = set(
                            self.session.picked_cards[i] if i < len(self.session.picked_cards) else []
                        )
                        remaining_ids = [
                            cid for cid in slot_ids if cid not in picked_from_slot
                        ]
                        for name in self.set_data.get_names_by_id(remaining_ids):
                            returnable_picks_by_name.setdefault(name, []).append(
                                return_pick
                            )

                for card in raw_cards:
                    card_copy: CardData = {**card}
                    name = card.get(constants.DATA_FIELD_NAME, "")
                    card_copy["returnable_at"] = sorted(
                        returnable_picks_by_name.get(name, [])
                    )
                    pack_cards.append(card_copy)

                return pack_cards
            return []

    @property
    def cards_per_pick(self):
        """Returns the number of cards taken per passing round (usually 1, or 2 for PickTwo)."""
        if self.session.draft_type in [
            constants.LIMITED_TYPE_DRAFT_PICK_TWO,
            constants.LIMITED_TYPE_DRAFT_PICK_TWO_TRAD,
            constants.LIMITED_TYPE_DRAFT_PICK_TWO_QUICK,
        ]:
            return 2
        return 1

    def retrieve_taken_cards(self) -> List[CardData]:
        with self.lock:
            return self.set_data.get_data_by_id(self.session.taken_cards)

    def retrieve_current_pack_and_pick(self):
        with self.lock:
            return self.session.current_pack, self.session.current_pick

    def retrieve_current_limited_event(self):
        with self.lock:
            return (self.session.draft_sets[0] if self.session.draft_sets else ""), self.session.draft_label

    def _record_pack(self, pack, pick, card_ids):
        if (
            self.session.draft_history
            and self.session.draft_history[-1]["Pack"] == pack
            and self.session.draft_history[-1]["Pick"] == pick
        ):
            return
        if not self.session.draft_history or (
            self.session.draft_history[-1]["Pack"] != pack
            or self.session.draft_history[-1]["Pick"] != pick
        ):
            self.session.draft_history.append({"Pack": pack, "Pick": pick, "Cards": card_ids})

    def retrieve_draft_history(self):
        with self.lock:
            return self.session.draft_history
