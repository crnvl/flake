{ config, ... }:

{
  # Shared group key: whoever has it can see and post positions. The link to
  # hand out is https://d3nav.shimme.rs/#<key>.
  age.secrets.d3nav-key.file = ../../../hosts/shimmers/secrets/d3nav-key.age;
  # Login for the 40c3 map while it is still a preview. Only sent when asked.
  age.secrets.d3nav-upstream-login.file = ../../../hosts/shimmers/secrets/d3nav-upstream-login.age;

  # Sets up its own nginx virtual host.
  services.d3nav = {
    enable = true;
    domain = "d3nav.shimme.rs";
    groupKeyFile = config.age.secrets.d3nav-key.path;
    upstreamLoginFile = config.age.secrets.d3nav-upstream-login.path;
  };
}
