class TestAbsoluteExtrusion:
    """Absolute E (M82): a move's E is a position, so what it feeds is the step
    from the last one (upstream #3716). It used to make the parser decline and
    leave a stopped print to the linear estimate."""

    def test_m82_counts_the_steps_between_positions(self):
        from backend.app.utils.threemf_tools import parse_gcode_layer_filament_usage

        gcode = "M82\nM620 S0\nM73 L1\nG1 X1 Y1 E5.0\nG1 X2 Y2 E10.0\n"
        assert parse_gcode_layer_filament_usage(gcode) == {1: {0: 10.0}}

    def test_g92_resets_the_position_without_feeding(self):
        from backend.app.utils.threemf_tools import parse_gcode_layer_filament_usage

        gcode = "M82\nM620 S0\nM73 L1\nG1 E5\nG92 E0\nG1 E3\nM73 L2\nG1 E4\n"
        assert parse_gcode_layer_filament_usage(gcode) == {1: {0: 8.0}, 2: {0: 9.0}}

    def test_a_retraction_counts_as_in_relative_mode(self):
        """The retract is a step back and is not counted; the un-retract is
        counted, exactly as the relative stream counts the same pair."""
        from backend.app.utils.threemf_tools import parse_gcode_layer_filament_usage

        absolute = "M82\nM620 S0\nM73 L1\nG1 E5\nG1 E4.2\nG1 E5\n"
        relative = "M83\nM620 S0\nM73 L1\nG1 E5\nG1 E-0.8\nG1 E0.8\n"
        assert parse_gcode_layer_filament_usage(absolute) == parse_gcode_layer_filament_usage(relative)

    def test_the_position_moves_while_no_filament_is_selected(self):
        """A purge before the first M620 still moves the coordinate: the first
        selected move feeds only its own step."""
        from backend.app.utils.threemf_tools import parse_gcode_layer_filament_usage

        gcode = "M82\nG1 E20\nM620 S1\nM73 L1\nG1 E23\n"
        assert parse_gcode_layer_filament_usage(gcode) == {1: {1: 3.0}}

    def test_m83_after_m82_is_relative_again(self):
        from backend.app.utils.threemf_tools import parse_gcode_layer_filament_usage

        gcode = "M82\nM620 S0\nM73 L1\nG1 E5\nM83\nG1 E2\n"
        assert parse_gcode_layer_filament_usage(gcode) == {1: {0: 7.0}}

    def test_m83_stream_still_parses(self):
        from backend.app.utils.threemf_tools import parse_gcode_layer_filament_usage

        gcode = "M83\nM620 S0\nM73 L1\nG1 X1 Y1 E5.0\nG1 X2 Y2 E5.0\n"
        result = parse_gcode_layer_filament_usage(gcode)
        assert result and result[1][0] == 10.0
