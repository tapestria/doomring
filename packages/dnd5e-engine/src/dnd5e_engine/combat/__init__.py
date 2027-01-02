"""The parts of the combat loop, which ``dnd5e_engine.orchestrator`` puts together. Each imports
only from the ones before it:

1. ``intents``
2. ``live_state``
3. ``roster``
4. ``feature_damage``
5. ``brutal_strike``
6. ``targeting``
7. ``dnd5e_engine.views``, which is outside this package because hosts import from it
8. ``effect_projection``
9. ``area_aiming``
10. ``names``
11. ``turn_log``
12. ``event_folding``
13. ``context``
14. ``saves``
15. ``effects``
16. ``monster_planning``
17. ``conjurations``
18. ``harm``
19. ``reactions``

Nothing in this package is public: hosts import from ``dnd5e_engine``."""
