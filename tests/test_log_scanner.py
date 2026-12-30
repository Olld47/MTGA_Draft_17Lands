"""
tests/test_log_scanner.py
Test suite for the ArenaScanner class logic.
"""

import pytest
import os
from unittest.mock import patch, MagicMock
from src import constants
from src.log_scanner import ArenaScanner
from tests.test_log_scanner_data import (
    TEST_SETS,
    MSH_CONTENDER_DRAFT_ENTRIES_2026_7_7,
    TDM_PREMIER_DRAFT_ENTRIES_2025_4_8,
    OTJ_PREMIER_DRAFT_ENTRIES_2024_5_7,
    MKM_PREMIER_DRAFT_ENTRIES,
    OTJ_QUICK_DRAFT_ENTRIES,
    DMU_QUICK_DRAFT_ENTRIES_2024_5_7,
    TDM_QUICK_DRAFT_ENTRIES_2025_4_8,
    OTJ_TRAD_DRAFT_ENTRIES_2024_5_7,
    DSK_SEALED_ENTRIES_2024_9_24,
    ARENA_OPEN_TEST_ENTRIES,
    DSK_SEALED_NAVIGATION_ENTRY,
    CONSECUTIVE_DRAFT_ENTRIES,
    OM1_PICK_TWO_PREMIER_DRAFT_ENTRIES,
    TMT_PICK_TWO_DRAFT_ENTRIES_2026_03_03,
    POWERED_CUBE_DRAFT_ENTRIES,
    OTJ_EVENT_ENTRY,
    OTJ_P1P1_ENTRY,
    OTJ_P1P1_CARD_NAMES,
    OTJ_PREMIER_SNAPSHOT,
)

TEST_SETS_DIRECTORY = os.path.join(os.getcwd(), "tests", "data")


@pytest.fixture(name="session_scanner", scope="session")
def fixture_session_scanner(tmp_path_factory):
    log_file = tmp_path_factory.mktemp("session_scanner_log") / "Player.log"
    scanner = ArenaScanner(
        str(log_file),
        TEST_SETS,
        sets_location=TEST_SETS_DIRECTORY,
        retrieve_unknown=True,
        state_file=str(
            tmp_path_factory.mktemp("session_scanner_state")
            / "active_draft_state.json"
        ),
    )
    scanner.log_enable(False)
    yield scanner


@pytest.fixture(name="function_scanner", scope="function")
def fixture_function_scanner(tmp_path):
    log_file = tmp_path / "Player.log"
    scanner = ArenaScanner(
        str(log_file),
        TEST_SETS,
        sets_location=TEST_SETS_DIRECTORY,
        retrieve_unknown=False,
        state_file=str(tmp_path / "active_draft_state.json"),
    )
    scanner.log_enable(False)
    yield scanner


def event_test_cases(input_scanner, event_label, entry_label, expected, entry_string):
    """Generic test cases for verifying the log events"""
    # Write the entry to the scanner's own fake Player.log file (tmp_path)
    with open(
        input_scanner.arena_file, "a", encoding="utf-8", errors="replace"
    ) as log_file:
        log_file.write(f"{entry_string}\n")

    # Verify that a new event was detected
    new_event = input_scanner.draft_start_search()
    assert expected.new_event == new_event, (
        f"Test Failed: New Event, Set: {event_label}, {entry_label}, Expected: {expected.new_event}, Actual: {new_event}"
    )

    # Verify that new event data was collected
    data_update = input_scanner.draft_data_search()
    assert expected.data_update == data_update, (
        f"Test Failed: Data Update, Set: {event_label}, {entry_label}, Expected: {expected.data_update}, Actual: {data_update}"
    )

    # Verify the current set and event
    current_set, current_event = input_scanner.retrieve_current_limited_event()
    assert (expected.current_set, expected.current_event) == (
        current_set,
        current_event,
    ), (
        f"Test Failed: Set and Event, Set: {event_label}, {entry_label}, Expected: {(expected.current_set, expected.current_event)}, Actual: {(current_set, current_event)}"
    )

    # Verify the current pack, pick
    current_pack, current_pick = input_scanner.retrieve_current_pack_and_pick()
    assert (expected.current_pack, expected.current_pick) == (
        current_pack,
        current_pick,
    ), (
        f"Test Failed: Pack/Pick, Set: {event_label}, {entry_label}, Expected: {(expected.current_pack, expected.current_pick)}, Actual: {(current_pack, current_pick)}"
    )

    # Verify the pack cards
    pack = [x["name"] for x in input_scanner.retrieve_current_pack_cards()]
    assert expected.pack == pack, (
        f"Test Failed: Pack Cards, Set: {event_label}, {entry_label}, Expected: {expected.pack}, Actual: {pack}"
    )

    # Verify the card pool
    card_pool = [x["name"] for x in input_scanner.retrieve_taken_cards()]
    assert expected.card_pool == card_pool, (
        f"Test Failed: Card Pool, Set: {event_label}, {entry_label}, Expected: {expected.card_pool}, Actual: {card_pool}"
    )

    # Verify the missing cards
    missing = [x["name"] for x in input_scanner.retrieve_current_missing_cards()]
    assert expected.missing == missing, (
        f"Test Failed: Missing, Set: {event_label}, {entry_label}, Expected: {expected.missing}, Actual: {missing}"
    )

    # Verify picks
    picks = [x["name"] for x in input_scanner.retrieve_current_picked_cards()]
    assert expected.picks == picks, (
        f"Test Failed: Picks, Set: {event_label}, {entry_label}, Expected: {expected.picks}, Actual: {picks}"
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", TDM_PREMIER_DRAFT_ENTRIES_2025_4_8
)
def test_tdm_premier_draft_new(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "New TDM PremierDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", OTJ_PREMIER_DRAFT_ENTRIES_2024_5_7
)
def test_otj_premier_draft_new(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "New OTJ PremierDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", MKM_PREMIER_DRAFT_ENTRIES
)
def test_mkm_premier_draft_old(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "Old MKM PremierDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", TDM_QUICK_DRAFT_ENTRIES_2025_4_8
)
def test_tdm_quick_draft_new(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "New TDM QuickDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", DMU_QUICK_DRAFT_ENTRIES_2024_5_7
)
def test_dmu_quick_draft_new(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "New DMU QuickDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize("entry_label, expected, entry_string", OTJ_QUICK_DRAFT_ENTRIES)
def test_mkm_quick_draft_old(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "Old OTJ QuickDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", OTJ_TRAD_DRAFT_ENTRIES_2024_5_7
)
def test_quick_trad_draft_old(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "New OTJ TradDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize("entry_label, expected, entry_string", ARENA_OPEN_TEST_ENTRIES)
def test_arena_open(function_scanner, entry_label, expected, entry_string):
    event_test_cases(
        function_scanner,
        "Arena Open",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", DSK_SEALED_ENTRIES_2024_9_24
)
def test_dsk_sealed(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "New DSK Sealed",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", DSK_SEALED_NAVIGATION_ENTRY
)
def test_dsk_sealed_navigation(function_scanner, entry_label, expected, entry_string):
    if "Duplicate" in entry_label:
        function_scanner.session.event_string = "Sealed_DSK_20240924"
        function_scanner.session.draft_sets = ["DSK"]
        function_scanner.session.draft_label = "Sealed"

    event_test_cases(
        function_scanner,
        "DSK Sealed Navigation",
        entry_label,
        expected,
        entry_string,
    )


def test_consecutive_drafts_reset(function_scanner):
    """
    Verify that consecutive drafts of the exact same set and format are detected
    as new events due to different transaction IDs and fee payment. This test
    does not use parametrize to ensure the state accumulates sequentially.
    """
    for entry_label, expected, entry_string in CONSECUTIVE_DRAFT_ENTRIES:
        event_test_cases(
            function_scanner,
            "Consecutive Drafts",
            entry_label,
            expected,
            entry_string,
        )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", OM1_PICK_TWO_PREMIER_DRAFT_ENTRIES
)
def test_om1_pick_two_premier(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "Pick Two OM1 Premier Draft ",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", TMT_PICK_TWO_DRAFT_ENTRIES_2026_03_03
)
def test_tmt_pick_two_draft(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "TMT PickTwoDraft",
        entry_label,
        expected,
        entry_string,
    )


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", MSH_CONTENDER_DRAFT_ENTRIES_2026_7_7
)
def test_msh_contender_draft(session_scanner, entry_label, expected, entry_string):
    """Regression for issue #187: Contender drafts must be parsed as human live
    drafts so packs and picks are recognized during the draft."""
    event_test_cases(
        session_scanner,
        "MSH ContenderDraft",
        entry_label,
        expected,
        entry_string,
    )


def test_contender_draft_type_is_human_draft_int():
    """The ContenderDraft mapping must be an integer type code in the human
    draft family — a string value silently matches no parser dispatch branch."""
    from src import constants

    draft_type = constants.LIMITED_TYPES_DICT[
        constants.LIMITED_TYPE_STRING_DRAFT_CONTENDER
    ]
    assert isinstance(draft_type, int)
    assert draft_type != constants.LIMITED_TYPE_UNKNOWN


@pytest.mark.parametrize(
    "entry_label, expected, entry_string", POWERED_CUBE_DRAFT_ENTRIES
)
def test_powered_cube_premier(session_scanner, entry_label, expected, entry_string):
    event_test_cases(
        session_scanner,
        "Powered Cube Premier Draft ",
        entry_label,
        expected,
        entry_string,
    )


def test_scanner_retrieve_color_win_rate_mismatch_handling():
    """
    Verify that ArenaScanner correctly maps dataset keys to UI labels even if they are stored differently.
    """
    scanner = ArenaScanner("log.txt", MagicMock(), retrieve_unknown=False)

    # Mock dataset returning ratings with normalized keys (e.g., "WG")
    scanner.set_data.get_color_ratings = MagicMock(
        return_value={"WG": 55.5, "WR": 60.0}
    )

    # Mock constants to simulate the issue: DECK_FILTERS has "GW" (non-standard), data has "WG"
    with patch("src.constants.DECK_FILTERS", ["GW", "WR", "All Decks"]):
        deck_colors = scanner.retrieve_color_win_rate("Colors")

        # The key in the returned dict is the UI Label.
        # Since the code normalizes "GW" to "WG", the label becomes "WG (55.5%)"
        expected_label = "WG (55.5%)"

        # Verify the mapping exists: { Label : Original Filter Key }
        assert expected_label in deck_colors
        assert deck_colors[expected_label] == "GW"


def test_draft_history_recording(function_scanner):
    """
    Verify that draft history is recorded correctly across multiple packs/picks.
    """
    # 1. Simulate Event Start
    with open(
        function_scanner.arena_file, "a", encoding="utf-8", errors="replace"
    ) as log_file:
        log_file.write(f"{OTJ_EVENT_ENTRY}\n")
    function_scanner.draft_start_search()

    # 2. Simulate P1P1 (Pack Data)
    with open(
        function_scanner.arena_file, "a", encoding="utf-8", errors="replace"
    ) as log_file:
        log_file.write(f"{OTJ_P1P1_ENTRY}\n")
    function_scanner.draft_data_search()

    history = function_scanner.retrieve_draft_history()
    assert len(history) == 1
    assert history[0]["Pack"] == 1
    assert history[0]["Pick"] == 1
    # Check that card IDs are present (using OTJ_P1P1_ENTRY data)
    assert "90459" in history[0]["Cards"]  # Vadmir, New Blood

    # 3. Simulate P1P2 (Pack Data) - Note: Using the P1P2 entry that wasn't skipped
    P1P2_VALID_ENTRY = r'[UnityCrossThreadLogger]Draft.Notify {"draftId":"87b408d1-43e0-4fb5-8c74-a1257fde087c","SelfPick":2,"SelfPack":1,"PackCards":"90701,90416,90606,90524,90481,90588,90440,90418,90353,90494,90360,90609,90548"}'

    with open(
        function_scanner.arena_file, "a", encoding="utf-8", errors="replace"
    ) as log_file:
        log_file.write(f"{P1P2_VALID_ENTRY}\n")
    function_scanner.draft_data_search()

    history = function_scanner.retrieve_draft_history()
    assert len(history) == 2
    assert history[1]["Pack"] == 1
    assert history[1]["Pick"] == 2
    assert "90701" in history[1]["Cards"]

    # 4. Verify Clear Draft resets history
    function_scanner.clear_draft(True)
    assert len(function_scanner.retrieve_draft_history()) == 0


def test_process_json_sanitization(function_scanner):
    """Verify malformed JSON strings emitted by MTGA are intercepted and sanitized."""
    from src.utils import process_json

    # In MTGA, sometimes they write a string inside a string without escaping quotes:
    # "request":"{"EventName":"Draft"}"
    malformed_payload = (
        '{"id": "1", "request": "{\\"EventName\\": \\"PremierDraft\\"}"}'
    )

    result = process_json(malformed_payload)

    # Verify the string was converted to a nested dictionary
    assert isinstance(result, dict)
    assert "request" in result
    assert isinstance(result["request"], dict)
    assert result["request"]["EventName"] == "PremierDraft"


def test_draft_state_recovery(function_scanner):
    """
    Verify that draft state is successfully saved and recovered across scanner instances
    (Simulating an app crash or restart mid-draft).
    """
    import src.constants as constants

    # 1. Start a draft
    with open(
        function_scanner.arena_file, "a", encoding="utf-8", errors="replace"
    ) as log_file:
        log_file.write(f"{OTJ_EVENT_ENTRY}\n")
    function_scanner.draft_start_search()

    # 2. See P1P1
    with open(
        function_scanner.arena_file, "a", encoding="utf-8", errors="replace"
    ) as log_file:
        log_file.write(f"{OTJ_P1P1_ENTRY}\n")
    function_scanner.draft_data_search()

    # Verify state is in memory
    assert function_scanner.session.current_pack == 1
    assert function_scanner.session.current_pick == 1
    assert len(function_scanner.session.pack_cards[0]) > 0

    # 3. Create a NEW scanner instance, simulating an app restart.
    # It should automatically load persisted state in __init__.
    new_scanner = ArenaScanner(
        function_scanner.arena_file,
        TEST_SETS,
        sets_location=TEST_SETS_DIRECTORY,
        retrieve_unknown=True,
        state_file=function_scanner.session.state_file,
    )

    # 4. Verify the new scanner perfectly recovered the state from disk!
    assert new_scanner.session.draft_type == constants.LIMITED_TYPES_DICT["PremierDraft"]
    assert new_scanner.session.current_pack == 1
    assert new_scanner.session.current_pick == 1
    assert new_scanner.session.current_draft_id == "87b408d1-43e0-4fb5-8c74-a1257fde087c"
    assert len(new_scanner.session.pack_cards[0]) == len(function_scanner.session.pack_cards[0])


def test_cards_per_pick_logic(session_scanner):
    """Verify that Pick-Two events correctly identify they allow 2 cards per pick."""
    from src import constants

    # Regular Draft
    session_scanner.session.draft_type = constants.LIMITED_TYPE_DRAFT_PREMIER_V2
    assert session_scanner.cards_per_pick == 1

    # Pick Two Draft
    session_scanner.session.draft_type = constants.LIMITED_TYPE_DRAFT_PICK_TWO
    assert session_scanner.cards_per_pick == 2


def test_process_pack_data_duplicate_protection(session_scanner):
    """Verify that feeding the exact same pack data twice is ignored."""
    session_scanner.clear_draft(True)
    session_scanner.session.draft_type = 2
    session_scanner.session.number_of_players = 8

    # First time -> should return True (New high watermark)
    res1 = session_scanner._process_pack_data(pack=1, pick=1, pack_cards=["1", "2"])
    assert res1 is True

    # Second time with EXACT same cards -> should return False (Duplicate)
    res2 = session_scanner._process_pack_data(pack=1, pick=1, pack_cards=["1", "2"])
    assert res2 is False


def test_log_suspend(session_scanner):
    """Verify that log suspension changes the internal logger level to critical."""
    import logging

    # Enable logging first
    session_scanner.log_enable(True)
    assert session_scanner.draft_log.level == logging.INFO

    # Suspend it
    session_scanner.log_suspend(True)
    assert session_scanner.draft_log.level == logging.CRITICAL

    # Unsuspend it
    session_scanner.log_suspend(False)
    assert session_scanner.draft_log.level == logging.INFO


def test_scanner_color_win_rate_hides_zero_percent_pairs():
    """Pairs the dataset lists at 0.0% (no games) are not offered; pairs with
    any win rate are, however thin their per-card coverage. Auto and All Decks
    are always present."""
    from src import constants

    scanner = ArenaScanner("log.txt", MagicMock(), retrieve_unknown=False)
    scanner.set_data.get_color_ratings = MagicMock(
        return_value={"All Decks": 55.0, "WU": 57.2, "WR": 0.0, "UB": 0, "RG": None}
    )

    offered = scanner.retrieve_color_win_rate(constants.DECK_FILTER_FORMAT_COLORS)

    assert set(offered.values()) == {
        constants.FILTER_OPTION_AUTO,
        constants.FILTER_OPTION_ALL_DECKS,
        "WU",
    }
    assert "WU (57.2%)" in offered


# Arena's "Y26_FRA_Bot_Draft_<date>" event names split on "_" into "Bot" and
# "Draft": neither matches a known type, so they used to fall through to the
# human PremierDraft catch-all and the bot-draft log messages were never read.
FRA_BOT_DRAFT_EVENT = r'[UnityCrossThreadLogger]==> EventJoin {"id":"450a2b19-8439-46ab-98e8-668b70e5bc12","request":"{\"EventName\":\"Y26_FRA_Bot_Draft_20261017\",\"EntryCurrencyType\":\"None\",\"EntryCurrencyPaid\":0,\"CustomTokenId\":null,\"EventChoice\":\"\",\"DebugIgnoreEntryLimits\":false}"}'
FRA_BOT_DRAFT_STATUS_P1P1 = r'{"CurrentModule":"BotDraft","Payload":"{\"Result\":\"Success\",\"EventName\":\"Y26_FRA_Bot_Draft_20261017\",\"DraftStatus\":\"PickNext\",\"PackNumber\":0,\"PickNumber\":0,\"NumCardsToPick\":1,\"DraftPack\":[\"106360\",\"106259\",\"106355\",\"106272\",\"106237\"],\"PackStyles\":[],\"PickedCards\":[],\"PickedStyles\":[]}"}'
FRA_BOT_DRAFT_STATUS_P1P2 = r'{"CurrentModule":"BotDraft","Payload":"{\"Result\":\"Success\",\"EventName\":\"Y26_FRA_Bot_Draft_20261017\",\"DraftStatus\":\"PickNext\",\"PackNumber\":0,\"PickNumber\":1,\"NumCardsToPick\":1,\"DraftPack\":[\"106237\",\"106252\",\"106418\"],\"PackStyles\":[],\"PickedCards\":[\"106259\"],\"PickedStyles\":[]}"}'


@pytest.mark.parametrize("code, expected", [("DAR", "DOM"), ("DOM", "DOM"), ("DMU", "DMU")])
def test_dominaria_event_codes(function_scanner, code, expected):
    name = f"PremierDraft_{code}_20261215"
    with open(function_scanner.arena_file, "a", encoding="utf-8") as log_file:
        log_file.write(FRA_BOT_DRAFT_EVENT.replace("Y26_FRA_Bot_Draft_20261017", name) + "\n")

    assert function_scanner.draft_start_search()
    assert function_scanner.session.event_string == name
    assert function_scanner.retrieve_current_limited_event() == (expected, "PremierDraft")


def test_bot_draft_event_name_is_quick_draft(function_scanner):
    with open(function_scanner.arena_file, "a", encoding="utf-8") as log_file:
        log_file.write(FRA_BOT_DRAFT_EVENT + "\n")

    assert function_scanner.draft_start_search()
    assert function_scanner.retrieve_current_limited_event() == ("FRA", "QuickDraft")


def test_bot_draft_event_name_reads_pack_and_pick(function_scanner):
    def append(*lines):
        with open(function_scanner.arena_file, "a", encoding="utf-8") as log_file:
            log_file.write("\n".join(lines) + "\n")

    append(FRA_BOT_DRAFT_EVENT)
    assert function_scanner.draft_start_search()

    append(FRA_BOT_DRAFT_STATUS_P1P1)
    assert function_scanner.draft_data_search()
    assert function_scanner.retrieve_current_pack_and_pick() == (1, 1)

    append(
        r'[UnityCrossThreadLogger]==> BotDraftDraftPick {"id":"5d026cdb-91bd-4bbf-bcbf-4ef734670c3e","request":"{\"EventName\":\"Y26_FRA_Bot_Draft_20261017\",\"PickInfo\":{\"EventName\":\"Y26_FRA_Bot_Draft_20261017\",\"CardIds\":[\"106259\"],\"PackNumber\":0,\"PickNumber\":0}}"}',
        FRA_BOT_DRAFT_STATUS_P1P2,
    )
    assert function_scanner.draft_data_search()
    assert function_scanner.retrieve_current_pack_and_pick() == (1, 2)
    assert function_scanner.session.taken_cards == ["106259"]
    assert function_scanner.session.taken_cards == ["106259"]


def test_mislabelled_pick_two_draft_keeps_first_pack():
    """A Pick-Two draft logged under a standard event name is switched to
    Pick-Two on its first two-card pick. The P1P1 pack recorded before the
    switch must survive, or the P1P5 wheel shows no missing cards."""
    if os.path.exists(TEST_LOG_FILE_LOCATION):
        os.remove(TEST_LOG_FILE_LOCATION)
    scanner = ArenaScanner(
        TEST_LOG_FILE_LOCATION,
        TEST_SETS,
        sets_location=TEST_LOG_DIRECTORY,
        retrieve_unknown=True,
    )
    scanner.log_enable(False)
    try:
        for entry_label, expected, entry_string in OM1_PICK_TWO_PREMIER_DRAFT_ENTRIES:
            with open(function_scanner.arena_file, "a", encoding="utf-8") as log_file:
                log_file.write(
                    entry_string.replace("PickTwoDraft_OM1", "PremierDraft_OM1") + "\n"
                )
            scanner.draft_start_search()
            scanner.draft_data_search()

            assert scanner.retrieve_current_pack_and_pick() == (
                expected.current_pack,
                expected.current_pick,
            ), entry_label
            assert [
                x["name"] for x in scanner.retrieve_current_pack_cards()
            ] == expected.pack, entry_label
            assert [
                x["name"] for x in scanner.retrieve_taken_cards()
            ] == expected.card_pool, entry_label
            assert [
                x["name"] for x in scanner.retrieve_current_missing_cards()
            ] == expected.missing, entry_label

        assert scanner.draft_type == constants.LIMITED_TYPE_DRAFT_PICK_TWO
    finally:
        if os.path.exists(TEST_LOG_FILE_LOCATION):
            os.remove(TEST_LOG_FILE_LOCATION)


OTJ_QUICK_DRAFT_PICK_P1P9 = r'[UnityCrossThreadLogger]==> BotDraft_DraftPick {"id":"3b1f0c52-7d0e-4c1a-9a0e-2f6c1d8e4b17","request":"{\"Type\":1801,\"TransId\":\"3b1f0c52-7d0e-4c1a-9a0e-2f6c1d8e4b17\",\"Payload\":\"{\\\"EventName\\\":\\\"QuickDraft_OTJ_20240426\\\",\\\"PickInfo\\\":{\\\"EventName\\\":\\\"QuickDraft_OTJ_20240426\\\",\\\"CardId\\\":\\\"90627\\\",\\\"PackNumber\\\":0,\\\"PickNumber\\\":8}}\"}"}'


def test_quick_draft_pick_after_picked_cards_resync_counts_once(function_scanner):
    """When the log is missing picks 2-8, the pool is restored from the P1P9
    PickedCards list. The P1P9 pick lands in slot 0 and must be added once."""
    entries = {label: line for label, _, line in OTJ_QUICK_DRAFT_ENTRIES}

    def append(*lines):
        with open(function_scanner.arena_file, "a", encoding="utf-8") as log_file:
            log_file.write("\n".join(lines) + "\n")

    append(entries["Event Start"])
    assert function_scanner.draft_start_search()

    append(entries["P1P1 - Pack"], entries["P1P1 - Pick"], entries["P1P2 - Pack"])
    assert function_scanner.draft_data_search()
    assert function_scanner.session.taken_cards == ["90428"]

    append(entries["P1P9 - Pack"])
    assert function_scanner.draft_data_search()
    restored = list(function_scanner.session.taken_cards)
    assert len(restored) == 8

    append(OTJ_QUICK_DRAFT_PICK_P1P9)
    assert function_scanner.draft_data_search()
    assert function_scanner.session.taken_cards == restored + ["90627"]


def test_mislabelled_pick_two_draft_keeps_first_pack(tmp_path):
    """A Pick-Two draft logged under a standard event name is switched to
    Pick-Two on its first two-card pick. The P1P1 pack recorded before the
    switch must survive, or the P1P5 wheel shows no missing cards.

    Needs retrieve_unknown=True: the pack IDs are not in the fixture dataset,
    so they resolve to raw-ID placeholders rather than to names.
    """
    scanner = ArenaScanner(
        str(tmp_path / "Player.log"),
        TEST_SETS,
        sets_location=TEST_SETS_DIRECTORY,
        retrieve_unknown=True,
        state_file=str(tmp_path / "active_draft_state.json"),
    )
    scanner.log_enable(False)
    for entry_label, expected, entry_string in OM1_PICK_TWO_PREMIER_DRAFT_ENTRIES:
        with open(scanner.arena_file, "a", encoding="utf-8") as log_file:
            log_file.write(
                entry_string.replace("PickTwoDraft_OM1", "PremierDraft_OM1") + "\n"
            )
        scanner.draft_start_search()
        scanner.draft_data_search()

        assert scanner.retrieve_current_pack_and_pick() == (
            expected.current_pack,
            expected.current_pick,
        ), entry_label
        assert [
            x["name"] for x in scanner.retrieve_current_pack_cards()
        ] == expected.pack, entry_label
        assert [
            x["name"] for x in scanner.retrieve_taken_cards()
        ] == expected.card_pool, entry_label
        assert [
            x["name"] for x in scanner.retrieve_current_missing_cards()
        ] == expected.missing, entry_label

    assert scanner.session.draft_type == constants.LIMITED_TYPE_DRAFT_PICK_TWO


@pytest.mark.parametrize(
    "event_name, expected_type",
    [
        # A complete format name embeds a shorter one: PickTwoTradDraft contains
        # TradDraft, PickTwoQuickDraft contains QuickDraft, TradSealed contains
        # Sealed. Each pair uses different rules and statistics, so the longer,
        # more specific name must win.
        ("PickTwoTradDraft_MKM_20240301", constants.LIMITED_TYPE_STRING_DRAFT_PICK_TWO_TRAD),
        ("PickTwoQuickDraft_MKM_20240301", constants.LIMITED_TYPE_STRING_DRAFT_PICK_TWO_QUICK),
        ("TradSealed_DSK_20240924", constants.LIMITED_TYPE_STRING_TRAD_SEALED),
        ("TradDraft_MKM_20240301", constants.LIMITED_TYPE_STRING_DRAFT_TRAD),
        ("QuickDraft_OTJ_20240426", constants.LIMITED_TYPE_STRING_DRAFT_QUICK),
    ],
)
def test_event_name_resolves_to_the_most_specific_format(
    tmp_path, event_name, expected_type
):
    """Guards the length-ordered scan of LIMITED_TYPES_DICT.

    Dict order happens to list the shorter names first, so without the sort
    PickTwoTradDraft resolves to TradDraft and TradSealed to Sealed.
    """
    scanner = ArenaScanner(
        str(tmp_path / "Player.log"),
        TEST_SETS,
        sets_location=TEST_SETS_DIRECTORY,
        retrieve_unknown=False,
        state_file=str(tmp_path / "active_draft_state.json"),
    )
    scanner.log_enable(False)

    matched, event_type, _, _, _ = scanner._ArenaScanner__check_standard_event(
        event_name
    )

    assert matched
    assert event_type == expected_type


def test_specific_special_event_wins_over_the_generic_one(tmp_path):
    """Guards the keyword-count ordering in __check_special_event.

    The default rules list "QualSealed" (keywords=["Qualifier"]) before
    "QualDraft" (keywords=["Qualifier", "Draft"]). Both match a Qualifier draft
    name, so an unordered scan returns the Sealed rule and mislabels the draft.
    """
    from src.limited_sets import SetDictionary, SetInfo, SpecialEvent

    set_list = SetDictionary(
        data={"DSK": SetInfo(seventeenlands=["DSK"], set_code="DSK")},
        special_events=[
            # The generic rule is listed first on purpose: only the keyword
            # ordering keeps it from shadowing the specific one.
            SpecialEvent(
                label="QualSealed",
                type=constants.LIMITED_TYPE_STRING_SEALED,
                set_code="DSK",
                keywords=["Qualifier"],
            ),
            SpecialEvent(
                label="QualDraft",
                type=constants.LIMITED_TYPE_STRING_DRAFT_PREMIER,
                set_code="DSK",
                keywords=["Qualifier", "Draft"],
            ),
        ],
    )
    scanner = ArenaScanner(
        str(tmp_path / "Player.log"),
        set_list,
        sets_location=TEST_SETS_DIRECTORY,
        retrieve_unknown=False,
        state_file=str(tmp_path / "active_draft_state.json"),
    )
    scanner.log_enable(False)

    matched, event_type, _, _, _ = scanner._ArenaScanner__check_special_event(
        "Qualifier_Draft_DSK_20240924"
    )

    assert matched
    assert event_type == constants.LIMITED_TYPE_STRING_DRAFT_PREMIER


def test_read_log_lines_handles_lf_crlf_and_bare_cr(tmp_path):
    """Offsets are byte positions so a resumed scan never re-reads a line."""
    from src.log_scanner import read_log_lines

    path = tmp_path / "Player.log"
    path.write_bytes(b"a\nb\r\nc\rd\r")

    rows = list(read_log_lines(str(path), 0))
    assert [line.strip() for line, _ in rows] == ["a", "b", "c", "d"]
    assert rows[-1][1] == 9  # byte offset after "a\nb\r\nc\rd\r"

    # Resuming from the saved offset yields nothing new (the trailing CR is
    # still incomplete) and never duplicates a consumed line.
    resumed = list(read_log_lines(str(path), rows[-1][1]))
    assert resumed == []

    # Once the rest of the CRLF arrives, the empty CR record is consumed and
    # the next complete line is delivered once.
    path.write_bytes(b"a\nb\r\nc\rd\r\ne\n")
    after = list(read_log_lines(str(path), rows[-1][1]))
    assert [line.strip() for line, _ in after if line.strip()] == ["e"]


def test_read_log_lines_accepts_cr_only_log_after_resume(tmp_path):
    """A bare-CR log resumes from a saved nonzero offset and reads the rest."""
    from src.log_scanner import read_log_lines

    path = tmp_path / "Player.log"
    path.write_bytes(b"first\rsecond\rthird\r")
    first = list(read_log_lines(str(path), 0))
    assert [line.strip() for line, _ in first] == ["first", "second", "third"]
    saved = first[0][1]  # byte offset after the first CR-only record
    assert saved == len(b"first\r")

    resumed = list(read_log_lines(str(path), saved))
    assert [line.strip() for line, _ in resumed] == ["second", "third"]
    assert resumed[-1][1] == len(b"first\rsecond\rthird\r")


def test_read_log_lines_bounded_chunks_on_large_cr_only_log(tmp_path):
    """A large CR-only log is consumed incrementally, not loaded as one blob."""
    from src.log_scanner import read_log_lines

    path = tmp_path / "Player.log"
    records = [f"record-{i:05d}".encode() + b"\r" for i in range(4000)]
    path.write_bytes(b"".join(records))

    rows = list(read_log_lines(str(path), 0))
    assert len(rows) == len(records)
    assert rows[0][0].strip() == "record-00000"
    assert rows[-1][1] == path.stat().st_size

    resumed = list(read_log_lines(str(path), rows[1999][1]))
    assert [line.strip() for line, _ in resumed] == [
        f"record-{i:05d}" for i in range(2000, 4000)
    ]


def test_read_log_lines_handles_separators_across_chunk_boundaries(tmp_path, monkeypatch):
    """CRLF and bare CR split across reads are delivered as single records."""
    import src.log_scanner as scanner

    path = tmp_path / "Player.log"
    path.write_bytes(b"a\r\nb\rc\nd\r\ne\n")
    monkeypatch.setattr(scanner, "READ_CHUNK_SIZE", 1)

    rows = list(scanner.read_log_lines(str(path), 0))
    assert [line.strip() for line, _ in rows] == ["a", "b", "c", "d", "e"]
    assert rows[-1][1] == path.stat().st_size


def test_read_log_lines_delivers_final_cr_record_at_eof(tmp_path):
    """A bare CR at EOF ends a record even when earlier records used LF/CRLF."""
    from src.log_scanner import read_log_lines

    path = tmp_path / "Player.log"
    path.write_bytes(b"first\nsecond\r\nthird\r")
    rows = list(read_log_lines(str(path), 0))
    assert [line.strip() for line, _ in rows] == ["first", "second", "third"]
    assert rows[-1][1] == path.stat().st_size
