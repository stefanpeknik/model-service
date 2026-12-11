"""Data shapes processes hand each other; every process may import them.

- invocation.py: an invocation (inputs, access, parameters, deadline).
- caller_request.py: the request a caller sends, which becomes an invocation.
- result.py: a run's result.
- pipeline_http.py: the pipeline runner's HTTP request and error codes.
- failures.py: failure codes, errors and the error envelope every process shares.
- log_context.py: the JSON log format and the execution id log lines carry.
- json_values.py: strict JSON values.
- scheduling.py: the scheduler as routes and providers see it: requests,
  views, statuses, outcomes, errors, and the `Scheduler` protocol.
- provider.py: `ProviderAdapter`, how a provider admits and finishes its jobs.
- input_access.py: how a run reaches a provider's inputs (`InputAccessFactory`).
"""
