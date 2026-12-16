from stc_robot.state import Command, Mode, RobotState, Timing


def make() -> RobotState:
    return RobotState(timing=Timing(dwell_seconds=1.5, absent_seconds=8, cooldown_seconds=20,
                                    session_start_timeout_seconds=20))


def test_greets_after_dwell_only():
    s = make()
    assert s.on_presence(True, 0.0) == []
    assert s.tick(1.0) == []
    assert s.tick(1.6) == [Command.START_CONVERSATION]
    assert s.mode is Mode.CONVERSATION


def test_passer_by_is_not_greeted():
    s = make()
    s.on_presence(True, 0.0)
    s.on_presence(False, 1.0)
    assert s.tick(5.0) == []
    assert s.mode is Mode.SIGNAGE


def test_ends_after_visitor_leaves():
    s = make()
    s.on_presence(True, 0.0)
    s.tick(2.0)
    s.on_session_started(3.0)
    s.on_presence(False, 10.0)
    assert s.tick(17.0) == []
    assert s.tick(18.1) == [Command.END_CONVERSATION]
    assert s.tick(19.0) == []  # requested only once
    s.on_session_ended(19.5)
    assert s.mode is Mode.COOLDOWN


def test_short_absence_does_not_end():
    s = make()
    s.on_presence(True, 0.0)
    s.tick(2.0)
    s.on_session_started(2.5)
    s.on_presence(False, 5.0)
    s.on_presence(True, 9.0)
    assert s.tick(30.0) == []
    assert s.mode is Mode.CONVERSATION


def test_ui_never_starts_session():
    s = make()
    s.on_presence(True, 0.0)
    s.tick(2.0)
    assert s.tick(22.1) == [Command.END_CONVERSATION]
    assert s.mode is Mode.COOLDOWN


def test_lingering_visitor_not_regreeted_until_they_leave():
    s = make()
    s.on_presence(True, 0.0)
    s.tick(2.0)
    s.on_session_started(2.0)
    s.on_session_ended(30.0)  # agent hung up while visitor still there
    assert s.tick(51.0) == []  # cooldown over -> signage
    assert s.mode is Mode.SIGNAGE
    s.on_presence(True, 52.0)
    assert s.tick(60.0) == []  # still the same visitor
    s.on_presence(False, 61.0)
    s.on_presence(True, 62.0)
    assert s.tick(63.6) == [Command.START_CONVERSATION]


def test_manual_start_and_external_session():
    s = make()
    assert s.on_manual_start(0.0) == [Command.START_CONVERSATION]
    assert s.on_manual_start(1.0) == []
    s.on_session_ended(5.0)
    assert s.mode is Mode.COOLDOWN
    s2 = make()
    s2.on_session_started(0.0)
    assert s2.mode is Mode.CONVERSATION and s2.session_active


def test_tap_while_the_camera_sees_nobody_is_not_cut_off():
    s = make()
    s.on_presence(True, 0.0)
    s.on_presence(False, 1.0)  # out of sight long before the tap
    assert s.on_manual_start(100.0) == [Command.START_CONVERSATION]
    s.on_session_started(101.0)
    assert s.tick(102.0) == []
    assert s.tick(107.0) == []
    assert s.tick(108.5) == [Command.END_CONVERSATION]  # still nobody 8 s in


def test_an_end_the_screen_never_confirms_does_not_hang_the_robot():
    s = RobotState()
    s.on_manual_start(0.0)
    s.on_session_started(1.0)
    s.on_presence(False, 2.0)
    s.tick(20.0)                       # visitor gone: asks the screen to end
    assert s.end_requested and s.mode is Mode.CONVERSATION
    s.tick(20.0 + s.timing.end_ack_seconds + 1)  # the page was reloaded: no session_ended
    assert s.mode is Mode.COOLDOWN
    s.tick(100.0)
    assert s.on_manual_start(101.0) == [Command.START_CONVERSATION]  # a tap works again


def test_screen_gone_ends_its_conversation():
    s = RobotState()
    s.on_manual_start(0.0)
    s.on_session_started(1.0)
    s.on_screen_gone(2.0)
    assert s.mode is Mode.COOLDOWN and not s.session_active
