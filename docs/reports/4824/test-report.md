# Test report: issue 4824

Targeted: tests/unit/test_fleet_models.py, test_llm_provider.py, test_seats.py, test_adversarial_gemini.py, test_agy_catalog.py, test_impl_transport_preflight.py, test_preflight_transport.py, test_preflight_loud_failure.py, test_model_record.py, test_gemini_verification_page.py, test_agy_agent_probe.py, test_agy_exit_probe.py: all pass after the changes.

`python assemblyzero/fleet_models.py --check` shows every role with a live model.

Full unit suite: result in the PR body.
