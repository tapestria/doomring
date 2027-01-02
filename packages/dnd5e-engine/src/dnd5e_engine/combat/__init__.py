"""The parts of the combat loop, which ``dnd5e_engine.orchestrator`` puts together. Each imports
only from the ones before it:

1. ``intents``
2. ``live_state``
3. ``roster``
4. ``feature_damage``
5. ``brutal_strike``
6. ``targeting``
7. ``effect_projection``
8. ``area_aiming``
9. ``dnd5e_engine.views``, which is outside this package because hosts import from it
10. ``names``
11. ``turn_log``
12. ``event_folding``
13. ``aiming``
14. ``context``
15. ``saves``
16. ``effects``
17. ``monster_planning``
18. ``resources``
19. ``conjurations``
20. ``harm``
21. ``pushes``
22. ``economy``
23. ``features``
24. ``target_gates``
25. ``gates``
26. ``riders``
27. ``run``
28. ``reactions``
29. ``movement``
30. ``monster_acts``
31. ``turn_hooks``
32. ``turn``
33. ``unarmed``
34. ``simple_acts``
35. ``opening``
36. ``player_act``

Nothing in this package is public: hosts import from ``dnd5e_engine``."""
