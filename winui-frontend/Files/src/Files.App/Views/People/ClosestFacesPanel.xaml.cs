// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.ViewModels.People;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Files.App.Views.People
{
	public sealed partial class ClosestFacesPanel : UserControl
	{
		public static readonly DependencyProperty ModelProperty =
			DependencyProperty.Register(nameof(Model), typeof(ClosestPeople), typeof(ClosestFacesPanel), new(null));

		public ClosestPeople Model
		{
			get => (ClosestPeople)GetValue(ModelProperty);
			set => SetValue(ModelProperty, value);
		}

		public event EventHandler<TeachPickPerson>? Picked;

		public ClosestFacesPanel()
			=> InitializeComponent();

		private void Person_Click(object sender, RoutedEventArgs e)
		{
			if ((sender as FrameworkElement)?.DataContext is TeachPickPerson person)
				Picked?.Invoke(this, person);
		}
	}
}
