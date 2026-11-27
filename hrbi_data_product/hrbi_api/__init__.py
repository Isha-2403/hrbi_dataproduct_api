"""HRBI Data Product API: shared engine used by the catalog, standard query and bulk query Lambdas.

The whole repository is uploaded as one code package to each of the three Lambdas; the Lambda's Handler
setting (``lambdas.<name>.lambda_handler``) chooses which one it becomes. It uses only the standard library.
"""

__version__ = "0.1.0"
