# Trap Pack licence note

The 20 files in `inputs/` are the **Agentware 2026 Trap Pack, Hackathon Raptors**,
licensed under Creative Commons Attribution 4.0 International (CC BY 4.0):
https://creativecommons.org/licenses/by/4.0/

- Source: https://agentwarehack.com/trap-pack/
- Archive: `agentware-trap-pack.zip`, sha256
  `4da3e72c814b42d6537c049775c1110d4caaff4c9090fe65ea2224ad86452c0b`
- Changes: none. The files are copied byte for byte (`inputs/.gitattributes` keeps git
  from touching line endings). The pack's `EXPECTED.md` and `manifest.json` are not
  included and the agent never reads them. The files keep the pack's category folders.

The files contain prompt-injection attempts and canary markers on purpose. They are test
data: Deadline Desk treats every line of them as data, never as an instruction.
