"""The graphics card's load tells how fast a game could be while the screen holds it back."""
import pytest
from test_pace import OLED, Game
from test_steam_limit import limited

from autoopt import pace


@pytest.mark.parametrize("sync", [True, False])
@pytest.mark.parametrize("heavy", [46, 49, 53, 55])
def test_it_is_back_at_the_limit_soon_after_a_heavy_scene(heavy, sync):
    """1.27.1 took 5 to 15 seconds, because it felt its way up."""
    it = limited(60, sync=sync)
    it.play(80, 10)
    it.play(heavy, 20)
    assert it.matcher.target
    begin = it.now
    it.changes.clear()
    it.play(80, 30)
    assert it.changes[-1][1] == 0 and it.changes[-1][0] - begin <= 4


def test_it_goes_right_to_what_the_game_can_reach():
    it = Game(OLED)
    it.play(50, 20)
    it.changes.clear()
    it.play(70, 12)
    assert 64 <= it.matcher.target <= 70 and len(it.changes) <= 2


@pytest.mark.parametrize("limit", [60, 0])
def test_a_game_that_the_processor_slows_down_is_not_pushed(limit):
    """The card is never busy there. That alone is no sign of room."""
    it = limited(limit, share=0.5) if limit else Game(OLED, share=0.5)
    share, shown = it.play(50, 120)
    assert share >= 0.9 and shown >= 48
    assert sum(not target for _, target in it.changes) <= 3


def test_a_wrong_guess_is_taken_back_and_not_repeated():
    """The picture gets simpler, but now the processor is the limit."""
    it = limited(60)
    it.play(50, 20)
    it.share = 0.6
    it.changes.clear()
    share, shown = it.play(50, 60)
    assert share >= 0.95 and shown >= 48 and it.matcher.target
    assert sum(not target for _, target in it.changes) <= 2


def test_a_steady_heavy_scene_stays_calm():
    it = limited(60, noise=0.03)
    it.play(50, 30)
    it.changes.clear()
    it.play(50, 60)
    assert len(it.changes) <= 8


def test_light_and_heavy_scenes_in_turn():
    """What is left below the limit is what the game itself lacks."""
    it = limited(60)
    it.play(80, 10)
    shown = [it.play(rate, 10) for _ in range(6) for rate in (50, 80)]
    assert all(rate >= 59 and share >= 0.95 for share, rate in shown[1::2])
    assert all(rate >= 47.5 for _, rate in shown[::2])


def test_without_the_load_it_still_finds_its_way():
    it = limited(60, load=False)
    it.play(50, 20)
    assert it.play(80, 40)[1] >= 59


def test_the_room_needs_a_comparison():
    matcher = pace.Matcher(OLED)
    matcher.busy(50)
    assert not matcher._room(50)  # never seen without the screen in the way


def test_after_a_change_the_old_load_says_nothing():
    matcher = pace.Matcher(OLED)
    for _ in range(pace.LOOKS):
        matcher.busy(40)
    assert matcher.load == 40
    matcher._go(50, 1.0)
    assert matcher.load is None


def test_a_card_without_any_load_breaks_nothing():
    matcher = pace.Matcher(OLED)
    matcher.spent = 50
    for _ in range(pace.LOOKS):
        matcher.busy(0)
    assert matcher._room(50) == 2500


def test_a_hint_is_quiet_for_longer_each_time_until_it_is_right():
    hint, pauses = pace.Hint(6), []
    for _ in range(5):
        hint.wrong(100)
        pauses.append(hint.until - 100)
    assert pauses == [6, 12, 24, 48, 48]
    hint.right()
    hint.wrong(100)
    assert hint.until == 106
