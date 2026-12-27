"""The parts of the combat loop, which ``dnd5e_engine.orchestrator`` puts together. Each imports
only from the ones before it:

1. ``intents``
2. ``live_state``
3. ``roster``
4. ``feature_damage``
5. ``targeting``
6. ``dnd5e_engine.views``, which is outside this package because hosts import from it
7. ``effect_projection``
8. ``area_aiming``
9. ``event_folding``
10. ``monster_planning``

Nothing in this package is public: hosts import from ``dnd5e_engine``."""
