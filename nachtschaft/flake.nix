# Nachtschaft's fork of pretix, built the way nixos-config builds the shop's
# pretix (its nixpkgs, our plugin, the service fees), but from this source.
{
  description = "Nachtschaft's pretix fork: preview";

  inputs = {
    # nixos-config's nixpkgs, whose pretix is the fork's base (2026.9.3).
    nixpkgs.url = "github:NixOS/nixpkgs/c555305170f8bdcc9d420912c04cdf3d6d61d08c";
    plugin = {
      url = "git+ssh://git@code.e42.nl:2222/nachtschaft/pretix-plugin.git?ref=main";
      flake = false;
    };
    website = {
      url = "git+ssh://git@code.e42.nl:2222/nachtschaft/website.git?ref=master";
      flake = false;
    };
  };

  outputs =
    {
      nixpkgs,
      plugin,
      website,
      ...
    }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      source = pkgs.lib.cleanSourceWith {
        src = ../.;
        filter = path: _: !(pkgs.lib.hasPrefix (toString ../. + "/nachtschaft") (toString path));
      };
      fork = pkgs.pretix.overridePythonAttrs (_: {
        src = source;
        doCheck = false;
      });
      nachtschaft = (pkgs.pretix.python.pkgs.callPackage "${plugin}/default.nix" {
        inherit website;
        inherit (pkgs) tailwindcss_4 pretix;
      }).overridePythonAttrs (_: { doCheck = false; });
    in
    {
      packages.${system} = {
        # This source's pretix with pytest and pretix's test dependencies:
        # nachtschaft/test.sh runs src/tests against it under eos's memory
        # cap, which a test run inside a Nix build would escape (OPS-4).
        testenv = pkgs.pretix.python.withPackages (
          ps:
          [
            (ps.toPythonModule fork)
          ]
          ++ (with ps; [
            pytest
            pytest-xdist
            pytest-mock
            pytest-django
            pytest-asyncio
            pytest-rerunfailures
            freezegun
            fakeredis
            responses
            pypdfium2
          ])
        );
        plugin = nachtschaft;
        preview =
          (pkgs.pretix.override {
            plugins = [
              nachtschaft
              pkgs.pretix.plugins.servicefees
            ];
          }).overridePythonAttrs
            (_: {
              src = source;
              # pretix's own suite runs in CI; the preview needs the build.
              doCheck = false;
            });
      };
    };
}
