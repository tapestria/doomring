"""The parts of the combat loop, which ``dnd5e_engine.orchestrator`` puts together. Each imports
only from the ones before it:

1. ``intents``
2. ``live_state``
3. ``roster``
4. ``act``
5. ``feature_damage``
6. ``brutal_strike``
7. ``targeting``
8. ``effect_projection``
9. ``area_aiming``
10. ``dnd5e_engine.views``, which is outside this package because hosts import from it
11. ``names``
12. ``turn_log``
13. ``event_folding``
14. ``aiming``
15. ``context``
16. ``saves``
17. ``effects``
18. ``monster_planning``
19. ``resources``
20. ``conjurations``
21. ``harm``
22. ``pushes``
23. ``economy``
24. ``features``
25. ``target_gates``
26. ``gates``
27. ``riders``
28. ``run``
29. ``reactions``
30. ``movement``
31. ``monster_acts``
32. ``turn_hooks``
33. ``turn``
34. ``unarmed``
35. ``simple_acts``
36. ``opening``
37. ``player_act``

Nothing in this package is public: hosts import from ``dnd5e_engine``."""
