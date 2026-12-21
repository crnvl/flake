{ pkgs, lib, ... }:

let
  screen-record = pkgs.writeShellApplication {
    name = "niri-record";
    runtimeInputs = with pkgs; [
      wl-screenrec
      slurp
      libnotify
      coreutils
    ];
    text = ''
      outdir="$HOME/Videos/recordings"
      pidfile="$XDG_RUNTIME_DIR/niri-record.pid"
      mkdir -p "$outdir"

      if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
        kill -INT "$(cat "$pidfile")"
        rm -f "$pidfile"
        notify-send "Screen recording" "Stopped — saved to $outdir" || true
        exit 0
      fi
      rm -f "$pidfile"

      file="$outdir/$(date +%Y-%m-%d_%H-%M-%S).mp4"

      if [ "''${1:-}" = "area" ]; then
        geometry="$(slurp)" || exit 0
        setsid wl-screenrec --geometry "$geometry" --filename "$file" &
      else
        setsid wl-screenrec --filename "$file" &
      fi

      echo $! > "$pidfile"
      notify-send "Screen recording" "Started — $file" || true
    '';
  };
in
{
  home.packages =
    with pkgs;
    [
      wl-screenrec
      slurp
    ]
    ++ [ screen-record ];

  xdg.configFile.niri-config.force = true;

  programs.niri.settings = {
    layout = {
      # Tight gaps: TUIs are dense, and windows should read as adjacent
      # panes rather than floating cards.
      gaps = 4;
      center-focused-column = "never";

      preset-column-widths = [
        { proportion = 1. / 3.; }
        { proportion = 1. / 2.; }
        { proportion = 2. / 3.; }
      ];

      default-column-width = {
        proportion = 0.5;
      };

      # Every window gets a frame, like panes in tmux or Midnight Commander,
      # and the focused one brightens. This uses `border` rather than
      # `focus-ring` on purpose: focus-ring only draws around the *active*
      # window, so unfocused windows would have no frame at all -- which is
      # not how a pane-based TUI looks.
      focus-ring.enable = false;

      border = {
        enable = true;
        width = 2;
        active.color = "#c9c9c9"; # Theme.fg
        inactive.color = "#3a3a3a"; # below Theme.dim so it recedes
        urgent.color = "#f4f4f4"; # Theme.bright
      };

      # Soft blurred drop shadows are the least terminal-like thing there is.
      shadow.enable = false;

      insert-hint.display.color = "#c9c9c9";

      tab-indicator = {
        gap = 2;
        width = 4;
        position = "left";
        active.color = "#c9c9c9";
        inactive.color = "#3a3a3a";
      };
    };

    overview.backdrop-color = "#0b0b0b";

    prefer-no-csd = true;

    spawn-at-startup = [
      { argv = [ "quickshell" "-c" "tui" ]; }
    ];

    environment.DISPLAY = ":0";

    window-rules = [
      # FL Studio's main window asks for fullscreen; its dialogs and plugin
      # windows open normally.
      {
        matches = [
          {
            app-id = "^fl64\\.exe$";
            title = "^FL Studio";
          }
        ];
        open-fullscreen = true;
      }
      # FL Studio is a Delphi app, and Wine maps Delphi's hidden application
      # window (no title, never drawn) as a real one, which shows up as a
      # white window. Keep it out of the way: floating, 1x1, invisible, and
      # never focused.
      {
        matches = [
          {
            app-id = "^fl64\\.exe$";
            title = "^$";
          }
        ];
        open-fullscreen = false;
        open-floating = true;
        open-focused = false;
        default-column-width.fixed = 1;
        default-window-height.fixed = 1;
        opacity = 0.0;
      }
    ];

    binds = {
      "Mod+Shift+Slash".action.show-hotkey-overlay = [ ];

      "Mod+T" = {
        hotkey-overlay.title = "Open a Terminal: alacritty";
        action.spawn = [ "alacritty" ];
      };

      "Mod+D" = {
        hotkey-overlay.title = "Run an Application: fuzzel";
        action.spawn = [ "fuzzel" ];
      };

      # audio -- the wrapper scripts are gone; Quickshell's OSD provides the
      # visual feedback that waybar's notification ticker used to.
      "XF86AudioRaiseVolume" = {
        allow-when-locked = true;
        action.spawn-sh = "wpctl set-volume -l 1.5 @DEFAULT_AUDIO_SINK@ 5%+";
      };
      "XF86AudioLowerVolume" = {
        allow-when-locked = true;
        action.spawn-sh = "wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%-";
      };
      "XF86AudioMute" = {
        allow-when-locked = true;
        action.spawn-sh = "wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle";
      };
      "XF86AudioMicMute" = {
        allow-when-locked = true;
        action.spawn-sh = "wpctl set-mute @DEFAULT_AUDIO_SOURCE@ toggle";
      };

      # media
      "XF86AudioPlay" = {
        allow-when-locked = true;
        action.spawn-sh = "playerctl play-pause";
      };
      "XF86AudioStop" = {
        allow-when-locked = true;
        action.spawn-sh = "playerctl stop";
      };
      "XF86AudioPrev" = {
        allow-when-locked = true;
        action.spawn-sh = "playerctl previous";
      };
      "XF86AudioNext" = {
        allow-when-locked = true;
        action.spawn-sh = "playerctl next";
      };

      # brightness
      "XF86MonBrightnessUp" = {
        allow-when-locked = true;
        action.spawn-sh = "brightnessctl --class=backlight set 10%+";
      };
      "XF86MonBrightnessDown" = {
        allow-when-locked = true;
        action.spawn-sh = "brightnessctl --class=backlight set 10%-";
      };

      # general
      "Mod+O" = {
        repeat = false;
        action.toggle-overview = [ ];
      };
      "Mod+Q" = {
        repeat = false;
        action.close-window = [ ];
      };

      # focus
      "Mod+Left".action.focus-column-left = [ ];
      "Mod+Down".action.focus-window-down = [ ];
      "Mod+Up".action.focus-window-up = [ ];
      "Mod+Right".action.focus-column-right = [ ];
      "Mod+H".action.focus-column-left = [ ];
      "Mod+J".action.focus-window-down = [ ];
      "Mod+K".action.focus-window-up = [ ];
      "Mod+L".action.focus-column-right = [ ];

      # move columns/windows
      "Mod+Ctrl+Left".action.move-column-left = [ ];
      "Mod+Ctrl+Down".action.move-window-down = [ ];
      "Mod+Ctrl+Up".action.move-window-up = [ ];
      "Mod+Ctrl+Right".action.move-column-right = [ ];
      "Mod+Ctrl+H".action.move-column-left = [ ];
      "Mod+Ctrl+J".action.move-window-down = [ ];
      "Mod+Ctrl+K".action.move-window-up = [ ];
      "Mod+Ctrl+L".action.move-column-right = [ ];

      "Mod+Home".action.focus-column-first = [ ];
      "Mod+End".action.focus-column-last = [ ];
      "Mod+Ctrl+Home".action.move-column-to-first = [ ];
      "Mod+Ctrl+End".action.move-column-to-last = [ ];

      # monitor focus/move
      "Mod+Shift+Left".action.focus-monitor-left = [ ];
      "Mod+Shift+Down".action.focus-monitor-down = [ ];
      "Mod+Shift+Up".action.focus-monitor-up = [ ];
      "Mod+Shift+Right".action.focus-monitor-right = [ ];
      "Mod+Shift+H".action.focus-monitor-left = [ ];
      "Mod+Shift+J".action.focus-monitor-down = [ ];
      "Mod+Shift+K".action.focus-monitor-up = [ ];
      "Mod+Shift+L".action.focus-monitor-right = [ ];

      "Mod+Shift+Ctrl+Left".action.move-column-to-monitor-left = [ ];
      "Mod+Shift+Ctrl+Down".action.move-column-to-monitor-down = [ ];
      "Mod+Shift+Ctrl+Up".action.move-column-to-monitor-up = [ ];
      "Mod+Shift+Ctrl+Right".action.move-column-to-monitor-right = [ ];
      "Mod+Shift+Ctrl+H".action.move-column-to-monitor-left = [ ];
      "Mod+Shift+Ctrl+J".action.move-column-to-monitor-down = [ ];
      "Mod+Shift+Ctrl+K".action.move-column-to-monitor-up = [ ];
      "Mod+Shift+Ctrl+L".action.move-column-to-monitor-right = [ ];

      # workspace nav
      "Mod+Page_Down".action.focus-workspace-down = [ ];
      "Mod+Page_Up".action.focus-workspace-up = [ ];
      "Mod+U".action.focus-workspace-down = [ ];
      "Mod+I".action.focus-workspace-up = [ ];
      "Mod+Ctrl+Page_Down".action.move-column-to-workspace-down = [ ];
      "Mod+Ctrl+Page_Up".action.move-column-to-workspace-up = [ ];
      "Mod+Ctrl+U".action.move-column-to-workspace-down = [ ];
      "Mod+Ctrl+I".action.move-column-to-workspace-up = [ ];

      "Mod+Shift+Page_Down".action.move-workspace-down = [ ];
      "Mod+Shift+Page_Up".action.move-workspace-up = [ ];
      "Mod+Shift+U".action.move-workspace-down = [ ];
      "Mod+Shift+I".action.move-workspace-up = [ ];

      # scroll binds
      "Mod+WheelScrollDown" = {
        cooldown-ms = 150;
        action.focus-workspace-down = [ ];
      };
      "Mod+WheelScrollUp" = {
        cooldown-ms = 150;
        action.focus-workspace-up = [ ];
      };
      "Mod+Ctrl+WheelScrollDown" = {
        cooldown-ms = 150;
        action.move-column-to-workspace-down = [ ];
      };
      "Mod+Ctrl+WheelScrollUp" = {
        cooldown-ms = 150;
        action.move-column-to-workspace-up = [ ];
      };

      "Mod+WheelScrollRight".action.focus-column-right = [ ];
      "Mod+WheelScrollLeft".action.focus-column-left = [ ];
      "Mod+Ctrl+WheelScrollRight".action.move-column-right = [ ];
      "Mod+Ctrl+WheelScrollLeft".action.move-column-left = [ ];

      "Mod+Shift+WheelScrollDown".action.focus-column-right = [ ];
      "Mod+Shift+WheelScrollUp".action.focus-column-left = [ ];
      "Mod+Ctrl+Shift+WheelScrollDown".action.move-column-right = [ ];
      "Mod+Ctrl+Shift+WheelScrollUp".action.move-column-left = [ ];

      # workspace
      "Mod+1".action.focus-workspace = 1;
      "Mod+2".action.focus-workspace = 2;
      "Mod+3".action.focus-workspace = 3;
      "Mod+4".action.focus-workspace = 4;
      "Mod+5".action.focus-workspace = 5;
      "Mod+6".action.focus-workspace = 6;
      "Mod+7".action.focus-workspace = 7;
      "Mod+8".action.focus-workspace = 8;
      "Mod+9".action.focus-workspace = 9;
      "Mod+Ctrl+1".action.move-column-to-workspace = 1;
      "Mod+Ctrl+2".action.move-column-to-workspace = 2;
      "Mod+Ctrl+3".action.move-column-to-workspace = 3;
      "Mod+Ctrl+4".action.move-column-to-workspace = 4;
      "Mod+Ctrl+5".action.move-column-to-workspace = 5;
      "Mod+Ctrl+6".action.move-column-to-workspace = 6;
      "Mod+Ctrl+7".action.move-column-to-workspace = 7;
      "Mod+Ctrl+8".action.move-column-to-workspace = 8;
      "Mod+Ctrl+9".action.move-column-to-workspace = 9;

      # column management
      "Mod+BracketLeft".action.consume-or-expel-window-left = [ ];
      "Mod+BracketRight".action.consume-or-expel-window-right = [ ];
      "Mod+Comma".action.consume-window-into-column = [ ];
      "Mod+Period".action.expel-window-from-column = [ ];

      # resize/layout
      "Mod+R".action.switch-preset-column-width = [ ];
      "Mod+Shift+R".action.switch-preset-window-height = [ ];
      "Mod+Ctrl+R".action.reset-window-height = [ ];
      "Mod+F".action.maximize-column = [ ];
      "Mod+Shift+F".action.fullscreen-window = [ ];
      "Mod+Ctrl+F".action.expand-column-to-available-width = [ ];
      "Mod+C".action.center-column = [ ];
      "Mod+Ctrl+C".action.center-visible-columns = [ ];
      "Mod+Minus".action.set-column-width = "-10%";
      "Mod+Plus".action.set-column-width = "+10%";
      "Mod+Shift+Minus".action.set-window-height = "-10%";
      "Mod+Shift+Plus".action.set-window-height = "+10%";

      # floating/tabbed
      "Mod+V".action.toggle-window-floating = [ ];
      "Mod+Shift+V".action.switch-focus-between-floating-and-tiling = [ ];
      "Mod+W".action.toggle-column-tabbed-display = [ ];

      # screenshots
      "Print".action.screenshot = [ ];
      "Ctrl+Print".action.screenshot-screen = [ ];
      "Alt+Print".action.screenshot-window = [ ];

      # screen recording (toggle: press again to stop)
      "Mod+Print".action.spawn = [ (lib.getExe screen-record) ];
      "Mod+Shift+Print".action.spawn = [
        (lib.getExe screen-record)
        "area"
      ];

      # system
      "Mod+Escape" = {
        allow-inhibiting = false;
        action.toggle-keyboard-shortcuts-inhibit = [ ];
      };
      "Mod+Shift+E".action.quit = [ ];
      "Ctrl+Alt+Delete".action.quit = [ ];
      "Mod+Shift+P".action.power-off-monitors = [ ];
    };
  };
}
