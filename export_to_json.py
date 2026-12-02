import json
import joblib
import numpy as np


def make_json_serializable(obj):
  """Recursively converts NumPy types, Scikit-Learn models, and custom objects into standard Python dictionaries and lists so they can be saved as JSON."""
  if isinstance(obj, dict):
    return {str(k): make_json_serializable(v) for k, v in obj.items()}
  elif isinstance(obj, (list, tuple)):
    return [make_json_serializable(item) for item in obj]
  elif isinstance(obj, (np.integer, np.int64, np.int32)):
    return int(obj)
  elif isinstance(obj, (np.floating, np.float64, np.float32)):
    return float(obj)
  elif isinstance(obj, np.ndarray):
    return make_json_serializable(obj.tolist())
  elif hasattr(obj, "get_params"):  # Machine Learning Model (e.g. Scikit-Learn)
    return {
        "model_type": obj.__class__.__name__,
        "parameters": {
            k: make_json_serializable(v) for k, v in obj.get_params().items()
        },
    }
  else:
    return str(obj)


# 1. Load the binary file
bundle = joblib.load("model.joblib")

# 2. Extract and format binary details
json_data = make_json_serializable(bundle)

# 3. Export to a JSON file
with open("model_details.json", "w") as f:
  json.dump(json_data, f, indent=4)

print(
    "Successfully created model_details.json! You can now open it and use JSON"
    " Crack."
)