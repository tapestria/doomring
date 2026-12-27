"""The parts of the combat loop, which ``dnd5e_engine.orchestrator`` puts together. Each imports
only from the ones before it:

1. ``intents``
2. ``live_state``
3. ``roster``
4. ``targeting``
5. ``effect_projection``
6. ``area_aiming``
7. ``event_folding``
8. ``monster_planning``

None of this is public: hosts import from ``dnd5e_engine``."""
