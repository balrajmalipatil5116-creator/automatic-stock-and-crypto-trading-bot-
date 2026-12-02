import joblib

# Load the joblib bundle
bundle = joblib.load("model.joblib")

# Print the keys/structure
print("Keys in model file:", bundle.keys())
print("Model object:", bundle.get("model"))
print("Features used:", bundle.get("features"))