{ pkgs, ... }:

let
  # flyceleste: a fruit-fly connectome learning to play Celeste. The trainer
  # runs as aleph out of ~/flyceleste; this imports its progress (and the
  # live game's, synced up from the machine that plays it) into
  # victoriametrics every minute for the "flyceleste" dashboard.
  runDir = "/home/aleph/flyceleste/runs/fly";
  vmUrl = "http://127.0.0.1:8428";

  importer = pkgs.writers.writePython3 "flyceleste-metrics" {
    flakeIgnore = [ "E501" ];
  } (builtins.readFile ./flyceleste-metrics.py);
in
{
  systemd.services.flyceleste-metrics = {
    description = "flyceleste training progress for victoriametrics";
    after = [ "victoriametrics.service" ];

    # Skip quietly while the trainer has never run here.
    unitConfig.ConditionPathExists = "${runDir}/train.log";

    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${importer} ${runDir} ${vmUrl}";

      # The run directory lives in aleph's (private) home.
      User = "aleph";
      NoNewPrivileges = true;
      PrivateTmp = true;
      ProtectSystem = "strict";
      ProtectHome = "read-only";
    };
  };

  systemd.timers.flyceleste-metrics = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "2min";
      OnUnitActiveSec = "1min";
    };
  };
}
