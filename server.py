az extension add -n containerapp --upgrade -y
az provider register -n Microsoft.App --wait
az provider register -n Microsoft.OperationalInsights --wait