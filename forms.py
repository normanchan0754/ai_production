from django import forms
from django.apps import apps


APSFile = apps.get_model("pki", "APS_File")
Factory = apps.get_model("pki", "Factory")
Season = apps.get_model("pki", "Season")


class APSFileForm(forms.ModelForm):
    fty_text = forms.ChoiceField(
        label="工廠",
        choices=(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    season_text = forms.MultipleChoiceField(
        label="季節",
        choices=(),
        widget=forms.CheckboxSelectMultiple,
        help_text="可在下拉選單中勾選多個季節。",
    )

    class Meta:
        model = APSFile
        fields = [
            "plan_text", "fty_text", "F_file",
            "only_style_text",
            "updatepo_bool", "updateplan_bool", "minqty_int",
            "season_text", "pocrd_last_date", "buydate_last_date",
            "planstart_date", "planend_date", "hours_per_day_int",
            "pre_leadtime_int", "priority_crd_int", "ascending_int",
            "material_priority_int", "lineselect_int", "optimize_bool",
            "memo_text",
        ]
        widgets = {
            "plan_text": forms.TextInput(attrs={"class": "form-control"}),
            "F_file": forms.ClearableFileInput(attrs={"class": "form-control"}),
            "only_style_text": forms.TextInput(attrs={"class": "form-control", "placeholder": "留空＝全部款式；多個同款用逗號分隔"}),
            "minqty_int": forms.NumberInput(attrs={"class": "form-control"}),
            "pocrd_last_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "buydate_last_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "planstart_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "planend_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "hours_per_day_int": forms.NumberInput(attrs={"class": "form-control"}),
            "pre_leadtime_int": forms.NumberInput(attrs={"class": "form-control"}),
            "priority_crd_int": forms.NumberInput(attrs={"class": "form-control"}),
            "ascending_int": forms.RadioSelect(attrs={"class": "form-check-input"}),
            "material_priority_int": forms.RadioSelect(attrs={"class": "form-check-input"}),
            "lineselect_int": forms.RadioSelect(attrs={"class": "form-check-input"}),
            "updatepo_bool": forms.CheckboxInput(attrs={
                "class": "form-check-input",
                "role": "switch",
            }),
            "updateplan_bool": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "optimize_bool": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "memo_text": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        factory_names = list(
            Factory.objects.filter(used_bool=True).order_by("name")
            .values_list("name", flat=True)
        )
        current_factory = getattr(self.instance, "fty_text", "") if self.instance else ""
        if current_factory and current_factory not in factory_names:
            factory_names.append(current_factory)
        self.fields["fty_text"].choices = [("", "請選擇工廠")] + [
            (name, name) for name in factory_names
        ]

        season_names = list(
            Season.objects.filter(used_bool=True).order_by("name")
            .values_list("name", flat=True)
        )
        current_seasons = [
            item.strip() for item in (getattr(self.instance, "season_text", "") or "").split(",")
            if item.strip()
        ]
        for name in current_seasons:
            if name not in season_names:
                season_names.append(name)
        self.fields["season_text"].choices = [(name, name) for name in season_names]
        if not self.is_bound:
            self.initial["season_text"] = current_seasons

        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean_season_text(self):
        return ", ".join(self.cleaned_data["season_text"])
