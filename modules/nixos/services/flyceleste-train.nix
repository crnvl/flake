{ pkgs, ... }:

let
  # flyceleste: a fruit-fly connectome learning to play Celeste. The trainer
  # lives in aleph's ~/flyceleste (code synced from the laptop); this runs it
  # as a service capped at 75% of the machine: 12 of 16 cores and 22 of 30
  # GiB, enforced by systemd at every moment.
  dir = "/home/aleph/flyceleste";

  python = pkgs.python3.withPackages (ps: with ps; [ numpy scipy pillow ]);

  # Arguments live next to the code (train.args) so the route can grow by
  # chapters without a rebuild: edit the file, `systemctl restart flyceleste-train`.
  start = pkgs.writeShellScript "flyceleste-train" ''
    set -eu
    cd ${dir}
    exec ${python}/bin/python -u -m flyceleste.train $(cat ${dir}/train.args)
  '';
in
{
  systemd.services.flyceleste-train = {
    description = "flyceleste trainer (fruit-fly connectome learns Celeste)";
    # not started at boot (2026-12-26: training paused, the TV keeps playing
    # the learned layers); resume with 
    # or put wantedBy = [ "multi-user.target" ] back
    after = [ "network.target" ];
    unitConfig.ConditionPathExists = "${dir}/train.args";

    # csim/ is compiled with gcc on first import
    path = [ pkgs.gcc pkgs.coreutils pkgs.bash ];
    environment = {
      PYTHONPATH = dir;
      OMP_NUM_THREADS = "4";
      OPENBLAS_NUM_THREADS = "4";
    };

    serviceConfig = {
      User = "aleph";
      ExecStart = start;
      Restart = "on-failure";
      RestartSec = "30s";
      StandardOutput = "append:${dir}/runs/fly/train.log";
      StandardError = "append:${dir}/runs/fly/train.log";

      # at most 75% of shimmers: 16 cores -> 12, 30 GiB -> 22 GiB
      CPUQuota = "1200%";
      # cores 12-15 belong to the Fruit Fly TV game and brain (flyceleste-tv):
      # the game renders on the CPU in lockstep with the brain, and sharing
      # cores with training made it run at ~35 instead of 60 fps
      AllowedCPUs = "0-11";
      MemoryHigh = "21G";
      MemoryMax = "22G";
      Nice = 15;
      IOSchedulingClass = "idle";
    };
  };
}
